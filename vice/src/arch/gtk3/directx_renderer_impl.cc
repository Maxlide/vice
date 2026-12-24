/**
 * \file directx_renderer_impl.cc
 * \brief   DirectX-based renderer for the GTK3 backend.
 *
 * \author David Hogan <david.q.hogan@gmail.com>
 */

/* This file is part of VICE, the Versatile Commodore Emulator.
 * See README for copyright notice.
 *
 *  This program is free software; you can redistribute it and/or modify
 *  it under the terms of the GNU General Public License as published by
 *  the Free Software Foundation; either version 2 of the License, or
 *  (at your option) any later version.
 *
 *  This program is distributed in the hope that it will be useful,
 *  but WITHOUT ANY WARRANTY; without even the implied warranty of
 *  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 *  GNU General Public License for more details.
 *
 *  You should have received a copy of the GNU General Public License
 *  along with this program; if not, write to the Free Software
 *  Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA
 *  02111-1307  USA.
 *
 */

#include "vice.h"

#include "directx_renderer_impl.h"

#ifdef WINDOWS_COMPILE

#include <d3dcompiler.h>
#include <dxgi1_5.h>

#include <assert.h>
#include <math.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>

extern "C"
{
#include "archdep.h"
#include "log.h"
#include "render_queue.h"
#include "resources.h"
#include "videoarch.h"
}

#include "directx_crt_shader.h"

#define CANVAS_LOCK() pthread_mutex_lock(context->canvas_lock_ptr)
#define CANVAS_UNLOCK() pthread_mutex_unlock(context->canvas_lock_ptr)
#define RENDER_LOCK() pthread_mutex_lock(&context->render_lock)
#define RENDER_UNLOCK() pthread_mutex_unlock(&context->render_lock)

#define DX_RELEASE(x) if (x) { (x)->Release(); (x) = NULL; }

/** \brief How long to wait for the display to accept another frame, in ms */
#define FRAME_LATENCY_TIMEOUT 100

/** \brief Log a failed DirectX call, but not over and over again each frame */
static void log_failure(vice_directx_renderer_context_t *context, const char *what, HRESULT result)
{
    if (context->last_failure == what && context->last_failure_result == result) {
        return;
    }
    context->last_failure = what;
    context->last_failure_result = result;
    vice_directx_impl_log_hresult(what, result);
}

/** \brief Log a failed DirectX call and start over with the next frame */
static void build_failed(vice_directx_renderer_context_t *context, const char *what, HRESULT result)
{
    log_failure(context, what, result);
    vice_directx_destroy_context_impl(context);
}

/** \brief Create the swap chain, using the best presentation model available */
static HRESULT create_swap_chain(vice_directx_renderer_context_t *context)
{
    static const struct {
        DXGI_SWAP_EFFECT effect;
        UINT flags;
    } models[] = {
        /* Windows 10, needed for variable refresh rates */
        { DXGI_SWAP_EFFECT_FLIP_DISCARD,
          DXGI_SWAP_CHAIN_FLAG_FRAME_LATENCY_WAITABLE_OBJECT | DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING },
        { DXGI_SWAP_EFFECT_FLIP_DISCARD, DXGI_SWAP_CHAIN_FLAG_FRAME_LATENCY_WAITABLE_OBJECT },
        /* Windows 8.1 */
        { DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL, DXGI_SWAP_CHAIN_FLAG_FRAME_LATENCY_WAITABLE_OBJECT },
        /* everything else */
        { DXGI_SWAP_EFFECT_DISCARD, 0 }
    };
    HRESULT result = E_FAIL;
    BOOL allow_tearing = FALSE;
    IDXGIFactory5 *factory5;

    if (SUCCEEDED(context->dxgi_factory->QueryInterface(__uuidof(IDXGIFactory5), (void **)&factory5))) {
        if (FAILED(factory5->CheckFeatureSupport(DXGI_FEATURE_PRESENT_ALLOW_TEARING, &allow_tearing, sizeof(allow_tearing)))) {
            allow_tearing = FALSE;
        }
        factory5->Release();
    }

    for (size_t i = 0; i < ARRAYSIZE(models); i++) {
        DXGI_SWAP_CHAIN_DESC1 desc = { 0 };

        if ((models[i].flags & DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING) && !allow_tearing) {
            continue;
        }

        desc.Width              = 0;                            /* use automatic sizing */
        desc.Height             = 0;
        desc.Format             = DXGI_FORMAT_B8G8R8A8_UNORM;   /* this is the most common swapchain format */
        desc.Stereo             = false;
        desc.SampleDesc.Count   = 1;                            /* don't use multi-sampling */
        desc.SampleDesc.Quality = 0;
        desc.BufferUsage        = DXGI_USAGE_RENDER_TARGET_OUTPUT;
        desc.BufferCount        = 2;                            /* use double buffering to enable flip */
        desc.Scaling            = DXGI_SCALING_STRETCH;
        desc.SwapEffect         = models[i].effect;
        desc.Flags              = models[i].flags;

        result =
            context->dxgi_factory->CreateSwapChainForHwnd(
                context->d3d_device,
                context->window,
                &desc,
                NULL,                       /* Windowed swap chain */
                NULL,                       /* Don't restrict output device */
                &context->d3d_swap_chain
                );
        if (SUCCEEDED(result)) {
            context->swap_chain_flags = desc.Flags;
            log_verbose(LOG_DEFAULT, "DirectX: %s presentation, tearing %s.",
                        desc.SwapEffect == DXGI_SWAP_EFFECT_DISCARD ? "blit" : "flip",
                        (desc.Flags & DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING) ? "allowed" : "not available");
            break;
        }
    }
    if (FAILED(result)) {
        return result;
    }

    /* Ensure that DXGI doesn't queue more than one frame at a time. */
    if (context->swap_chain_flags & DXGI_SWAP_CHAIN_FLAG_FRAME_LATENCY_WAITABLE_OBJECT) {
        IDXGISwapChain2 *swap_chain2;

        result = context->d3d_swap_chain->QueryInterface(__uuidof(IDXGISwapChain2), (void **)&swap_chain2);
        if (FAILED(result)) {
            return result;
        }
        swap_chain2->SetMaximumFrameLatency(1);
        context->frame_latency_event = swap_chain2->GetFrameLatencyWaitableObject();
        context->frame_latency_passed = false;
        swap_chain2->Release();
    } else {
        context->dxgi_device->SetMaximumFrameLatency(1);
    }
    return S_OK;
}

static void build_directx_resources(vice_directx_renderer_context_t *context)
{
    HRESULT result = S_OK;

    /*
     * Device dependent resources
     */

    /* Direct2D Factory for later */

    if (!context->d2d_factory) {
        D2D1_FACTORY_OPTIONS d2d_factory_options;
        ZeroMemory(&d2d_factory_options, sizeof(d2d_factory_options));

        result =
            D2D1CreateFactory(
                D2D1_FACTORY_TYPE_MULTI_THREADED,
                __uuidof(ID2D1Factory1),
                &d2d_factory_options,
                (void **)&context->d2d_factory
                );
        if (FAILED(result)) {
            build_failed(context, "D2D1CreateFactory1", result);
            return;
        }
    }

    /* Create the Direct 3D device */

    D3D_FEATURE_LEVEL featureLevels[] =
        {
            D3D_FEATURE_LEVEL_11_1,
            D3D_FEATURE_LEVEL_11_0,
            D3D_FEATURE_LEVEL_10_1,
            D3D_FEATURE_LEVEL_10_0,
            D3D_FEATURE_LEVEL_9_3,
            D3D_FEATURE_LEVEL_9_2,
            D3D_FEATURE_LEVEL_9_1
        };

    if (!context->d3d_device) {
        ID3D11Device *d3d_device;
        ID3D11DeviceContext *d3d_device_context;
        result =
            D3D11CreateDevice(
                nullptr,                            /* default gpu adapter */
                D3D_DRIVER_TYPE_HARDWARE,
                0,                                  /* no software renderer implementation DLL */
                D3D11_CREATE_DEVICE_BGRA_SUPPORT,   /* needed for Direct2D compatibility */
                featureLevels,
                ARRAYSIZE(featureLevels),
                D3D11_SDK_VERSION,
                &d3d_device,
                NULL,                               /* don't return resulting feature level */
                &d3d_device_context
                );
        if (FAILED(result)) {
            build_failed(context, "D3D11CreateDevice", result);
            return;
        }

        result = d3d_device->QueryInterface(__uuidof(ID3D11Device1), (void **)&context->d3d_device);
        if (FAILED(result)) {
            build_failed(context, "ID3D11Device1", result);
            return;
        }
        d3d_device->Release();

        result = d3d_device_context->QueryInterface(__uuidof(ID3D11DeviceContext1), (void **)&context->d3d_device_context);
        if (FAILED(result)) {
            build_failed(context, "ID3D11DeviceContext1", result);
            return;
        }
        d3d_device_context->Release();
    }

    /* Get the underlying DXGI Device */

    if (!context->dxgi_device) {
        result = context->d3d_device->QueryInterface(__uuidof(IDXGIDevice), (void **)&context->dxgi_device);
        if (FAILED(result)) {
            build_failed(context, "QueryInterface IDXGIDevice", result);
            return;
        }
    }

    /* now get the Direct2D device and device context */

    if (!context->d2d_device) {
        result = context->d2d_factory->CreateDevice(context->dxgi_device, &context->d2d_device);
        if (FAILED(result)) {
            build_failed(context, "CreateDevice ID2D1Device", result);
            return;
        }

        result =
            context->d2d_device->CreateDeviceContext(
                D2D1_DEVICE_CONTEXT_OPTIONS_NONE,
                &context->d2d_device_context
                );
        if (FAILED(result)) {
            build_failed(context, "CreateDeviceContext ID2D1DeviceContext", result);
            return;
        }
    }

    /* Set up some image processing effects */

    if (!context->d2d_effect_strip_alpha) {
        /* Set alpha = 1, wonder if there's a more efficient way */
        D2D1_MATRIX_5X4_F strip_alpha_matrix =
            D2D1::Matrix5x4F(
                1, 0, 0, 0,
                0, 1, 0, 0,
                0, 0, 1, 0,
                0, 0, 0, 0,
                0, 0, 0, 1
                );
        context->d2d_device_context->CreateEffect(CLSID_D2D1ColorMatrix, &context->d2d_effect_strip_alpha);
        context->d2d_effect_strip_alpha->SetValue(D2D1_COLORMATRIX_PROP_COLOR_MATRIX, strip_alpha_matrix);
    }

    if (!context->d2d_effect_premultiply_alpha) {
        /* VICE produces straight alpha images, Direct2D works with premultiplied alpha */
        context->d2d_device_context->CreateEffect(CLSID_D2D1Premultiply, &context->d2d_effect_premultiply_alpha);
    }

    if (!context->d2d_effect_combine) {
        /* Combine two bitmaps, used to stitch interlaced bitmaps */
        context->d2d_device_context->CreateEffect(CLSID_D2D1Composite, &context->d2d_effect_combine);
    }

    if (!context->d2d_effect_scale) {
        /* And scale up the final result */
        context->d2d_device_context->CreateEffect(CLSID_D2D1Scale, &context->d2d_effect_scale);
    }

    /*
     * Size dependent resources
     */

    /* Get the DXGI Adapter */

    if (!context->dxgi_adapter) {
        result = context->dxgi_device->GetAdapter(&context->dxgi_adapter);
        if (FAILED(result)) {
            build_failed(context, "GetAdapter IDXGIAdapter", result);
            return;
        }
    }

    /* Don't forget the DXGI Factory! You nearly forgot didn't you. */

    if (!context->dxgi_factory) {
        result = context->dxgi_adapter->GetParent(IID_PPV_ARGS(&context->dxgi_factory));
        if (FAILED(result)) {
            build_failed(context, "dxgi_factory", result);
            return;
        }
    }

    /* Now we need to create a swap chain for our hwnd */

    if (!context->d3d_swap_chain) {
        result = create_swap_chain(context);
        if (FAILED(result)) {
            build_failed(context, "CreateSwapChainForHwnd", result);
            return;
        }
    }

    /*
     * Frame dependant resources
     */

    /* Get a DXGI surface representing the backbuffer */

    if (!context->dxgi_surface && context->d3d_swap_chain) {
        result = context->d3d_swap_chain->GetBuffer(0, IID_PPV_ARGS(&context->dxgi_surface));
        if (FAILED(result)) {
            build_failed(context, "dxgi_surface", result);
            return;
        }
    }

    /* Create a bitmap from the DXGI surface */
    FLOAT dpiX, dpiY;
    context->d2d_factory->GetDesktopDpi(&dpiX, &dpiY);

    if (!context->dxgi_bitmap) {
        D2D1_BITMAP_PROPERTIES1 bitmap_properties =
            D2D1::BitmapProperties1(
                D2D1_BITMAP_OPTIONS_TARGET | D2D1_BITMAP_OPTIONS_CANNOT_DRAW,
                D2D1::PixelFormat(DXGI_FORMAT_B8G8R8A8_UNORM, D2D1_ALPHA_MODE_PREMULTIPLIED),
                dpiX,
                dpiY
                );

        result =
            context->d2d_device_context->CreateBitmapFromDxgiSurface(
                context->dxgi_surface,
                bitmap_properties,
                &context->dxgi_bitmap
                );
        if (FAILED(result)) {
            build_failed(context, "dxgi_bitmap", result);
            return;
        }
    }
}

/** \brief Release everything that refers to the buffers of the swap chain */
static void release_swap_chain_buffers(vice_directx_renderer_context_t *context)
{
    if (context->d2d_device_context) {
        context->d2d_device_context->SetTarget(NULL);
    }
    DX_RELEASE(context->dxgi_bitmap);
    DX_RELEASE(context->dxgi_surface);
    DX_RELEASE(context->backbuffer_view);

    /* DirectX defers the destruction of objects, but we need it to happen now */
    if (context->d3d_device_context) {
        context->d3d_device_context->ClearState();
        context->d3d_device_context->Flush();
    }
}

static void destroy_size_dependent_resources(vice_directx_renderer_context_t *context)
{
    release_swap_chain_buffers(context);

    if (context->frame_latency_event) {
        CloseHandle(context->frame_latency_event);
        context->frame_latency_event = NULL;
    }
    DX_RELEASE(context->d3d_swap_chain);
    DX_RELEASE(context->dxgi_factory);
    DX_RELEASE(context->dxgi_adapter);

    /* A window can't have two flip model swap chains, so really get rid of it */
    if (context->d3d_device_context) {
        context->d3d_device_context->Flush();
    }
}

/** \brief Adapt the swap chain to the new size of the window */
static void resize_swap_chain(vice_directx_renderer_context_t *context)
{
    HRESULT result;

    if (!context->d3d_swap_chain) {
        return;
    }

    release_swap_chain_buffers(context);
    result = context->d3d_swap_chain->ResizeBuffers(0, 0, 0, DXGI_FORMAT_UNKNOWN, context->swap_chain_flags);
    if (FAILED(result)) {
        log_failure(context, "ResizeBuffers", result);
        destroy_size_dependent_resources(context);
    }
}

static void destroy_crt_image(vice_directx_renderer_context_t *context)
{
    DX_RELEASE(context->crt_image_bitmap);
    DX_RELEASE(context->crt_image_view);
}

static void destroy_device_dependent_resources(vice_directx_renderer_context_t *context)
{
    DX_RELEASE(context->render_bitmap);
    DX_RELEASE(context->previous_frame_render_bitmap);

    destroy_crt_image(context);
    DX_RELEASE(context->crt_vertex_shader);
    DX_RELEASE(context->crt_pixel_shader);
    DX_RELEASE(context->crt_constants);
    DX_RELEASE(context->crt_sampler);

    DX_RELEASE(context->d2d_effect_scale);
    DX_RELEASE(context->d2d_effect_combine);
    DX_RELEASE(context->d2d_effect_premultiply_alpha);
    DX_RELEASE(context->d2d_effect_strip_alpha);
    DX_RELEASE(context->d2d_device_context);
    DX_RELEASE(context->d2d_device);
    DX_RELEASE(context->dxgi_device);
    DX_RELEASE(context->d3d_device_context);
    DX_RELEASE(context->d3d_device);
    DX_RELEASE(context->d2d_factory);
}

void vice_directx_destroy_context_impl(vice_directx_renderer_context_t *context)
{
    destroy_size_dependent_resources(context);
    destroy_device_dependent_resources(context);
}

static void build_render_bitmap(vice_directx_renderer_context_t *context, backbuffer_t *backbuffer)
{
    HRESULT result = S_OK;

    if (context->d2d_device_context) {
        if (backbuffer->interlace_field != context->current_interlace_field) {
            /* Retain the previous bitmaps to use in interlaced mode */
            ID2D1Bitmap *swap_bitmap              = context->previous_frame_render_bitmap;
            unsigned int swap_width               = context->previous_frame_bitmap_width;
            unsigned int swap_height              = context->previous_frame_bitmap_height;
            context->previous_frame_render_bitmap = context->render_bitmap;
            context->previous_frame_bitmap_width  = context->bitmap_width;
            context->previous_frame_bitmap_height = context->bitmap_height;
            context->render_bitmap                = swap_bitmap;
            context->bitmap_width                 = swap_width;
            context->bitmap_height                = swap_height;
            context->current_interlace_field      = backbuffer->interlace_field;
        }

        /* Is it sill the right size? */
        /* HACK - need to track each bitmap size */
        if (context->render_bitmap && (context->bitmap_width != backbuffer->width || context->bitmap_height != backbuffer->height)) {
            /* Nope, release it and let another be created */
            DX_RELEASE(context->render_bitmap);
        }

        /* Create bitmaps, if needed */
        if (!context->render_bitmap)
        {
            /*
             * Create the Direct2D bitmap used to get the emu display into the gpu
             */

            D2D1_BITMAP_PROPERTIES bitmap_properies;
            bitmap_properies.pixelFormat = D2D1::PixelFormat(DXGI_FORMAT_R8G8B8A8_UNORM, D2D1_ALPHA_MODE_IGNORE);
            context->d2d_factory->GetDesktopDpi(&bitmap_properies.dpiX, &bitmap_properies.dpiY);

            result =
                context->d2d_device_context->CreateBitmap(
                    D2D1::SizeU(backbuffer->width, backbuffer->height),
                    bitmap_properies,
                    &context->render_bitmap);

            if (FAILED(result)) {
                log_failure(context, "CreateBitmap", result);
                return;
            }

            context->bitmap_width  = backbuffer->width;
            context->bitmap_height = backbuffer->height;
        }

        context->interlaced = backbuffer->interlaced;
        context->pixel_aspect_ratio = backbuffer->pixel_aspect_ratio;

        /* Copy the emulated screen to the Bitmap */
        D2D1_RECT_U bitmap_rect = D2D1::RectU(0, 0, backbuffer->width, backbuffer->height);

        result =
            context->render_bitmap->CopyFromMemory(
                &bitmap_rect,
                backbuffer->pixel_data,
                backbuffer->width * 4);
        if (FAILED(result)) {
            log_failure(context, "CopyFromMemory", result);
            DX_RELEASE(context->render_bitmap);
            return;
        }
    }
}

static void recalculate_layout(video_canvas_t *canvas, vice_directx_renderer_context_t *context)
{
    int rotate = canvas->videoconfig->rotate;
    float scale_x;
    float scale_y;
    D2D1_SIZE_U  viewport_size_ddp;
    D2D1_SIZE_U  bitmap_size_ddp;

    if (!context->dxgi_bitmap || !context->render_bitmap) {
        return;
    }

    viewport_size_ddp   = context->dxgi_bitmap->GetPixelSize();
    bitmap_size_ddp     = context->render_bitmap->GetPixelSize();

    if (canvas->videoconfig->aspect_mode != VIDEO_ASPECT_MODE_NONE) {
        float viewport_aspect;
        float emulated_aspect;

        viewport_aspect = (float)viewport_size_ddp.width / viewport_size_ddp.height;
        emulated_aspect = (float)bitmap_size_ddp.width   / bitmap_size_ddp.height;

        if (canvas->videoconfig->aspect_mode == VIDEO_ASPECT_MODE_TRUE) {
            emulated_aspect *= context->pixel_aspect_ratio;
        } else {
            emulated_aspect *= canvas->videoconfig->aspect_ratio;
        }

        if (rotate) {
            emulated_aspect = 1.0f / emulated_aspect;
        }

        if (emulated_aspect < viewport_aspect) {
            scale_x = emulated_aspect / viewport_aspect;
            scale_y = 1.0f;
        } else {
            scale_x = 1.0f;
            scale_y = viewport_aspect / emulated_aspect;
        }
    } else {
        scale_x = 1.0f;
        scale_y = 1.0f;
    }

    /* Calculate the minimum drawing area size to be enforced by gtk */
    if (canvas->videoconfig->aspect_mode == VIDEO_ASPECT_MODE_TRUE) {
        context->window_min_width = ceil((float)context->bitmap_width * context->pixel_aspect_ratio);
        context->window_min_height = context->bitmap_height;
    } else {
        context->window_min_width = context->bitmap_width;
        context->window_min_height = context->bitmap_height;
    }
    if (rotate) {
        unsigned int swap = context->window_min_width;
        context->window_min_width = context->window_min_height;
        context->window_min_height = swap;
    }

    /* These values aren't used anywhere other than here in this renderer */
    canvas->screen_display_w = (viewport_size_ddp.width  * scale_x);
    canvas->screen_display_h = (viewport_size_ddp.height * scale_y);
    canvas->screen_origin_x = ((viewport_size_ddp.width  - canvas->screen_display_w) / 2.0);
    canvas->screen_origin_y = ((viewport_size_ddp.height - canvas->screen_display_h) / 2.0);

#if 0
    /*
     * Direct2D thinks in terms of device indepenent pixels,
     * but GTK gives us pixel sizes in device dependent pixel sizes.
     *
     * When rendering, we convert from DDP to DIP, this ensures that
     * our filter choice is applied rather than whatever D2D is doing
     * under the hood when you set dpi on the bitmap itself.
     */

    context->d2d_factory->GetDesktopDpi(&dpi_x, &dpi_y);

    /* Update the detination rect used directly by the renderer */
    context->render_dest_rect.left   =  canvas->screen_origin_x                             * 96.0f / dpi_x;
    context->render_dest_rect.right  = (canvas->screen_origin_x + canvas->screen_display_w) * 96.0f / dpi_x;
    context->render_dest_rect.top    =  canvas->screen_origin_y                             * 96.0f / dpi_y;
    context->render_dest_rect.bottom = (canvas->screen_origin_y + canvas->screen_display_h) * 96.0f / dpi_y;
#endif

    /* Update the detination rect used directly by the renderer */
    context->render_dest_rect.left   = canvas->screen_origin_x;
    context->render_dest_rect.right  = canvas->screen_origin_x + canvas->screen_display_w;
    context->render_dest_rect.top    = canvas->screen_origin_y;
    context->render_dest_rect.bottom = canvas->screen_origin_y + canvas->screen_display_h;
}

/** \brief Compile the CRT shader
 *
 * The compiler is a part of Windows since 8.1. It is loaded on demand, so VICE
 * still starts without it.
 */
static HRESULT build_crt_shader(vice_directx_renderer_context_t *context)
{
    HRESULT result;
    HMODULE library;
    pD3DCompile compile;
    ID3DBlob *code = NULL;
    ID3DBlob *messages = NULL;

    library = LoadLibraryExA("d3dcompiler_47.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!library) {
        return HRESULT_FROM_WIN32(GetLastError());
    }
    compile = (pD3DCompile)(void *)GetProcAddress(library, "D3DCompile");
    if (!compile) {
        result = HRESULT_FROM_WIN32(GetLastError());
        FreeLibrary(library);
        return result;
    }

    result = compile(crt_shader_source, sizeof(crt_shader_source) - 1, "crt", NULL, NULL,
                     "vs_main", "vs_4_0", D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &code, &messages);
    if (SUCCEEDED(result)) {
        result = context->d3d_device->CreateVertexShader(
                code->GetBufferPointer(), code->GetBufferSize(), NULL, &context->crt_vertex_shader);
    }
    DX_RELEASE(code);

    if (SUCCEEDED(result)) {
        DX_RELEASE(messages);
        result = compile(crt_shader_source, sizeof(crt_shader_source) - 1, "crt", NULL, NULL,
                         "ps_main", "ps_4_0", D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &code, &messages);
    }
    if (SUCCEEDED(result)) {
        result = context->d3d_device->CreatePixelShader(
                code->GetBufferPointer(), code->GetBufferSize(), NULL, &context->crt_pixel_shader);
    }
    if (FAILED(result) && messages) {
        log_error(LOG_DEFAULT, "CRT shader: %s", (const char *)messages->GetBufferPointer());
    }
    DX_RELEASE(code);
    DX_RELEASE(messages);
    FreeLibrary(library);

    if (SUCCEEDED(result)) {
        D3D11_BUFFER_DESC desc = { 0 };
        desc.ByteWidth = sizeof(crt_shader_constants_t);
        desc.Usage     = D3D11_USAGE_DEFAULT;
        desc.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
        result = context->d3d_device->CreateBuffer(&desc, NULL, &context->crt_constants);
    }
    if (SUCCEEDED(result)) {
        D3D11_SAMPLER_DESC desc = { };
        desc.Filter         = D3D11_FILTER_MIN_MAG_LINEAR_MIP_POINT;
        desc.AddressU       = D3D11_TEXTURE_ADDRESS_CLAMP;
        desc.AddressV       = D3D11_TEXTURE_ADDRESS_CLAMP;
        desc.AddressW       = D3D11_TEXTURE_ADDRESS_CLAMP;
        desc.ComparisonFunc = D3D11_COMPARISON_NEVER;
        desc.MaxAnisotropy  = 1;
        result = context->d3d_device->CreateSamplerState(&desc, &context->crt_sampler);
    }
    return result;
}

/** \brief Create the unscaled image that Direct2D draws and the CRT shader reads */
static HRESULT build_crt_image(vice_directx_renderer_context_t *context)
{
    HRESULT result;
    ID3D11Texture2D *texture = NULL;
    IDXGISurface *surface = NULL;
    D3D11_TEXTURE2D_DESC desc = { 0 };

    desc.Width            = context->bitmap_width;
    desc.Height           = context->bitmap_height;
    desc.MipLevels        = 1;
    desc.ArraySize        = 1;
    desc.Format           = DXGI_FORMAT_B8G8R8A8_UNORM;
    desc.SampleDesc.Count = 1;
    desc.Usage            = D3D11_USAGE_DEFAULT;
    desc.BindFlags        = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;

    result = context->d3d_device->CreateTexture2D(&desc, NULL, &texture);
    if (SUCCEEDED(result)) {
        result = context->d3d_device->CreateShaderResourceView(texture, NULL, &context->crt_image_view);
    }
    if (SUCCEEDED(result)) {
        result = texture->QueryInterface(__uuidof(IDXGISurface), (void **)&surface);
    }
    if (SUCCEEDED(result)) {
        result =
            context->d2d_device_context->CreateBitmapFromDxgiSurface(
                surface,
                D2D1::BitmapProperties1(
                    D2D1_BITMAP_OPTIONS_TARGET | D2D1_BITMAP_OPTIONS_CANNOT_DRAW,
                    D2D1::PixelFormat(DXGI_FORMAT_B8G8R8A8_UNORM, D2D1_ALPHA_MODE_PREMULTIPLIED)
                    ),
                &context->crt_image_bitmap
                );
    }
    DX_RELEASE(surface);
    DX_RELEASE(texture);

    context->crt_image_width  = context->bitmap_width;
    context->crt_image_height = context->bitmap_height;
    return result;
}

/** \brief Prepare the CRT shader for the current frame
 *
 * \return false if the shader can't be used on this system
 */
static bool prepare_crt_shader(vice_directx_renderer_context_t *context)
{
    HRESULT result = S_OK;

    if (context->crt_unavailable) {
        return false;
    }

    if (!context->crt_sampler) {
        result = build_crt_shader(context);
    }
    if (SUCCEEDED(result) && !context->backbuffer_view) {
        ID3D11Texture2D *texture;
        result = context->d3d_swap_chain->GetBuffer(0, IID_PPV_ARGS(&texture));
        if (SUCCEEDED(result)) {
            result = context->d3d_device->CreateRenderTargetView(texture, NULL, &context->backbuffer_view);
            texture->Release();
        }
    }
    if (SUCCEEDED(result)) {
        if (context->crt_image_width != context->bitmap_width || context->crt_image_height != context->bitmap_height) {
            destroy_crt_image(context);
        }
        if (!context->crt_image_bitmap) {
            result = build_crt_image(context);
        }
    }

    if (FAILED(result)) {
        /* When the GPU is gone it is not the fault of the shader, try again later */
        if (SUCCEEDED(context->d3d_device->GetDeviceRemovedReason())) {
            vice_directx_impl_log_hresult("CRT shader", result);
            log_warning(LOG_DEFAULT, "The CRT shader is not available, using bicubic filtering instead.");
            context->crt_unavailable = true;
        }
        return false;
    }
    return true;
}

/** \brief Draw the image prepared by Direct2D to the window using the CRT shader */
static void render_crt(vice_directx_renderer_context_t *context, int flipx, int flipy, int rotate, int rows_per_line)
{
    ID3D11DeviceContext1 *d3d = context->d3d_device_context;
    const D2D1_RECT_F *dest = &context->render_dest_rect;
    float width  = dest->right - dest->left;
    float height = dest->bottom - dest->top;
    float background[4] = {
        context->render_bg_colour.r, context->render_bg_colour.g, context->render_bg_colour.b, 1.0f
    };
    float sign_u = flipx ? -1.0f : 1.0f;
    float sign_v = flipy ? -1.0f : 1.0f;
    crt_shader_constants_t constants = { };
    D3D11_VIEWPORT viewport = { dest->left, dest->top, width, height, 0.0f, 1.0f };
    ID3D11ShaderResourceView *no_view = NULL;
    float stripe;

    if (rotate) {
        /* clockwise: the top of the image is on the right */
        constants.map_u[1] = sign_u;
        constants.map_u[2] = flipx ? 1.0f : 0.0f;
        constants.map_v[0] = -sign_v;
        constants.map_v[2] = flipy ? 0.0f : 1.0f;
    } else {
        constants.map_u[0] = sign_u;
        constants.map_u[2] = flipx ? 1.0f : 0.0f;
        constants.map_v[1] = sign_v;
        constants.map_v[2] = flipy ? 1.0f : 0.0f;
    }
    constants.dest_origin[0]  = dest->left;
    constants.dest_origin[1]  = dest->top;
    constants.dest_size[0]    = width;
    constants.dest_size[1]    = height;
    constants.source_size[0]  = context->bitmap_width;
    constants.source_size[1]  = context->bitmap_height;
    constants.rows_per_line   = rows_per_line;
    constants.lines           = (float)context->bitmap_height / rows_per_line;
    constants.pixels_per_line = (rotate ? width : height) / constants.lines;
    stripe = floorf((rotate ? height : width) / 1280.0f + 0.5f);
    constants.mask_stripe     = stripe < 1.0f ? 1.0f : stripe;
    constants.rotated         = rotate;

    /* Direct2D uses the same device context, so set up everything */
    d3d->ClearState();
    d3d->UpdateSubresource(context->crt_constants, 0, NULL, &constants, 0, 0);
    d3d->ClearRenderTargetView(context->backbuffer_view, background);
    d3d->OMSetRenderTargets(1, &context->backbuffer_view, NULL);
    d3d->RSSetViewports(1, &viewport);
    d3d->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    d3d->VSSetShader(context->crt_vertex_shader, NULL, 0);
    d3d->PSSetShader(context->crt_pixel_shader, NULL, 0);
    d3d->PSSetConstantBuffers(0, 1, &context->crt_constants);
    d3d->PSSetSamplers(0, 1, &context->crt_sampler);
    d3d->PSSetShaderResources(0, 1, &context->crt_image_view);
    d3d->Draw(3, 0);
    d3d->PSSetShaderResources(0, 1, &no_view);
}

/** \brief Wait until the display is ready for another frame
 *
 * Doing this first, instead of blocking in Present, keeps the latency low.
 */
static void wait_for_display(vice_directx_renderer_context_t *context)
{
    RENDER_LOCK();
    /* Every successful wait has to be followed by a Present before the next one */
    if (context->frame_latency_event && !context->frame_latency_passed) {
        context->frame_latency_passed =
            WaitForSingleObject(context->frame_latency_event, FRAME_LATENCY_TIMEOUT) == WAIT_OBJECT_0;
    }
    RENDER_UNLOCK();
}

void vice_directx_impl_async_render(void *job_data, void *pool_data)
{
    render_job_t job = (render_job_t)vice_ptr_to_int(job_data);
    video_canvas_t *canvas = (video_canvas_t *)pool_data;
    vice_directx_renderer_context_t *context = (vice_directx_renderer_context_t *)canvas->renderer_context;
    backbuffer_t *backbuffer;
    HRESULT result = S_OK;
    bool interlaced;
    int vsync = canvas->videoconfig->vsync;
    int filter = canvas->videoconfig->glfilter;
    int flipx = canvas->videoconfig->flipx;
    int flipy = canvas->videoconfig->flipy;
    int rotate;
    int rows_per_line;
    bool use_crt_shader;
    UINT present_flags = 0;
    float image_width;
    float image_height;
    D2D1::Matrix3x2F transform = D2D1::Matrix3x2F::Identity();
    DXGI_PRESENT_PARAMETERS present_parameters = { 0 };

    if (job == render_thread_init) {
        archdep_thread_init();

        /* Make sure the render thread wakes up and does its thing asap. */
        SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL);

        log_verbose(LOG_DEFAULT, "Render thread initialised");
        return;
    }

    if (job == render_thread_shutdown) {
        archdep_thread_shutdown();
        log_verbose(LOG_DEFAULT, "Render thread shutdown");
        return;
    }

    wait_for_display(context);

    CANVAS_LOCK();
    RENDER_LOCK();

    if (!context->render_queue || !context->window) {
        /* The window has been closed in the meantime */
        RENDER_UNLOCK();
        CANVAS_UNLOCK();
        return;
    }

    if (context->resized) {
        resize_swap_chain(context);
        context->resized = false;
    }

    build_directx_resources(context);

    /*
     * Update the bitmaps. All need to be processed for correct interlace rendering,
     * especially when the monitor is open and stepping through code.
     */

    backbuffer = render_queue_dequeue_for_display(context->render_queue);
    if (backbuffer) {
        build_render_bitmap(context, backbuffer);
        render_queue_return_to_pool(context->render_queue, backbuffer);
    }

    rotate = canvas->videoconfig->rotate;
    /* When interlaced, the rows in between are the lines of the other field */
    rows_per_line = context->interlaced || canvas->videoconfig->scaley < 1 ? 1 : canvas->videoconfig->scaley;
    recalculate_layout(canvas, context);

    interlaced = context->interlaced;

    CANVAS_UNLOCK();

    if (!context->d2d_device_context) {
        log_message(LOG_DEFAULT, "no render target, not rendering this frame");
        RENDER_UNLOCK();
        return;
    }

    use_crt_shader = false;
    if (filter == VIDEO_GLFILTER_CRT && context->render_bitmap) {
        use_crt_shader = prepare_crt_shader(context);
    }

    /* Each frame, set the backbuffer bitmap as the Direct2D render target. */
    context->d2d_device_context->SetTarget(use_crt_shader ? context->crt_image_bitmap : context->dxgi_bitmap);

    context->d2d_device_context->BeginDraw();
    context->d2d_device_context->SetTransform(D2D1::Matrix3x2F::Identity());
    context->d2d_device_context->Clear(&context->render_bg_colour);

    if (interlaced && context->previous_frame_render_bitmap && context->render_bitmap) {
        /* Render the previous frame ignoring alpha */
        context->d2d_effect_strip_alpha->SetInput(0, context->previous_frame_render_bitmap);

        /* Premultiply the alpha on the new frame */
        context->d2d_effect_premultiply_alpha->SetInput(0, context->render_bitmap);

        /* Combine the two processed bitmaps */
        context->d2d_effect_combine->SetInputEffect(0, context->d2d_effect_strip_alpha);
        context->d2d_effect_combine->SetInputEffect(1, context->d2d_effect_premultiply_alpha);

        context->d2d_effect_scale->SetInputEffect(0, context->d2d_effect_combine);
    } else {
        /* Render the current frame ignoring alpha */
        context->d2d_effect_strip_alpha->SetInput(0, context->render_bitmap);

        context->d2d_effect_scale->SetInputEffect(0, context->d2d_effect_strip_alpha);
    }

    if (use_crt_shader) {
        /* The shader does the scaling, flipping and rotation */
        image_width  = context->bitmap_width;
        image_height = context->bitmap_height;
    } else {
        /* Size of the image on the screen, before it gets rotated */
        image_width  = context->render_dest_rect.right - context->render_dest_rect.left;
        image_height = context->render_dest_rect.bottom - context->render_dest_rect.top;
        if (rotate) {
            float swap = image_width;
            image_width = image_height;
            image_height = swap;
        }

        if (flipx) {
            transform = transform * D2D1::Matrix3x2F(-1, 0, 0, 1, image_width, 0);
        }
        if (flipy) {
            transform = transform * D2D1::Matrix3x2F(1, 0, 0, -1, 0, image_height);
        }
        if (rotate) {
            /* 90 degrees clockwise */
            transform = transform * D2D1::Matrix3x2F(0, 1, -1, 0, image_height, 0);
        }
        transform = transform * D2D1::Matrix3x2F::Translation(
                context->render_dest_rect.left,
                context->render_dest_rect.top
                );
    }

    if (context->render_bitmap) {
        context->d2d_effect_scale->SetValue(
            2, /* D2D1_SCALE_PROP_INTERPOLATION_MODE, For some reason this enum value isn't picked up on msys */
            (use_crt_shader || filter == VIDEO_GLFILTER_NEAREST)
                ? 0   /* D2D1_SCALE_INTERPOLATION_MODE_NEAREST_NEIGHBOR */
                : filter == VIDEO_GLFILTER_BILINEAR
                    ? 1 /* D2D1_SCALE_INTERPOLATION_MODE_LINEAR */
                    : 5 /* D2D1_SCALE_INTERPOLATION_MODE_HIGH_QUALITY_CUBIC */
            );
        context->d2d_effect_scale->SetValue(
            0, /* D2D1_SCALE_PROP_SCALE, For some reason this enum value isn't picked up on msys */
            D2D1::Vector2F(
                image_width / context->bitmap_width,
                image_height / context->bitmap_height
                )
            );

        context->d2d_device_context->SetTransform(transform);
        context->d2d_device_context->DrawImage(context->d2d_effect_scale);
    }

    result = context->d2d_device_context->EndDraw();

    if (FAILED(result)) {
        log_failure(context, "EndDraw", result);
    }

    if (result != D2DERR_RECREATE_TARGET) {
        if (use_crt_shader) {
            render_crt(context, flipx, flipy, rotate, rows_per_line);
        }

        if (!vsync && (context->swap_chain_flags & DXGI_SWAP_CHAIN_FLAG_ALLOW_TEARING)) {
            present_flags |= DXGI_PRESENT_ALLOW_TEARING;
        }
        result = context->d3d_swap_chain->Present1(vsync ? 1 : 0, present_flags, &present_parameters);
        context->frame_latency_passed = false;

        if (SUCCEEDED(result)) {
            context->last_failure = NULL;
        } else {
            log_failure(context, "Present", result);
        }
    }

    if (FAILED(result)) {
        /* Usually the GPU has been reset or its driver updated, start over with the next frame */
        HRESULT reason = context->d3d_device->GetDeviceRemovedReason();
        if (FAILED(reason)) {
            log_failure(context, "Direct3D device removed", reason);
        }
        vice_directx_destroy_context_impl(context);
    }

    RENDER_UNLOCK();
}

/*
 * Implemented here because we can't include the vice headers in a cpp file
 */
void vice_directx_impl_log_windows_error(const char *prefix)
{
    vice_directx_impl_log_hresult(prefix, HRESULT_FROM_WIN32(GetLastError()));
}

/** \brief Log the error returned by a DirectX call */
void vice_directx_impl_log_hresult(const char *prefix, HRESULT result)
{
    char *error_message = NULL;

    FormatMessageA(
        FORMAT_MESSAGE_ALLOCATE_BUFFER |
            FORMAT_MESSAGE_FROM_SYSTEM |
            FORMAT_MESSAGE_IGNORE_INSERTS,
        NULL,
        (DWORD)result,
        MAKELANGID(LANG_ENGLISH, SUBLANG_ENGLISH_US),
        (LPSTR)&error_message,
        0,
        NULL);

    log_error(LOG_DEFAULT, "%s: %s (0x%08lx)", prefix,
              error_message ? error_message : "unknown error", (unsigned long)result);

    LocalFree(error_message);
}

#endif /* #ifdef WINDOWS_COMPILE */
