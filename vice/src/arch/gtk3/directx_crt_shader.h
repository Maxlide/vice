/**
 * \file directx_crt_shader.h
 * \brief   HLSL source of the CRT shader used by the DirectX renderer.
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
#ifndef VICE_DIRECTX_CRT_SHADER_H
#define VICE_DIRECTX_CRT_SHADER_H

/** \brief  Shader constants, must match the cbuffer in the HLSL source */
typedef struct crt_shader_constants_s {
    float map_u[4];         /**< screen position (0..1) to image u */
    float map_v[4];         /**< screen position (0..1) to image v */
    float dest_origin[2];   /**< top left of the picture in the window */
    float dest_size[2];     /**< size of the picture in the window */
    float source_size[2];   /**< size of the rendered image */
    float lines;            /**< number of emulated raster lines */
    float rows_per_line;    /**< rows in the rendered image per raster line */
    float pixels_per_line;  /**< window pixels per raster line */
    float mask_stripe;      /**< width of one phosphor stripe in pixels */
    float rotated;          /**< the tube is turned by 90 degrees */
    float padding;
} crt_shader_constants_t;

static const char crt_shader_source[] = R"hlsl(
cbuffer constants : register(b0)
{
    float4 map_u;
    float4 map_v;
    float2 dest_origin;
    float2 dest_size;
    float2 source_size;
    float  lines;
    float  rows_per_line;
    float  pixels_per_line;
    float  mask_stripe;
    float  rotated;
    float  padding;
};

Texture2D    image         : register(t0);
SamplerState image_sampler : register(s0);

/* One triangle that covers the whole viewport */
float4 vs_main(uint id : SV_VertexID) : SV_Position
{
    return float4(id == 1 ? 3.0 : -1.0, id == 2 ? -3.0 : 1.0, 0.0, 1.0);
}

/*
 * Linear light colour of a raster line. Only the first image row of a line is
 * used: with double scan the others are copies, or the darkened scanlines of
 * the CRT emulation done by the CPU, which would add up with ours.
 */
float3 raster_line(float u, float n)
{
    float  v = (clamp(n, 0.0, lines - 1.0) * rows_per_line + 0.5) / source_size.y;
    float  du = 0.5 / source_size.x;
    float3 c = image.SampleLevel(image_sampler, float2(u, v), 0).rgb * 0.5
             + image.SampleLevel(image_sampler, float2(u - du, v), 0).rgb * 0.25
             + image.SampleLevel(image_sampler, float2(u + du, v), 0).rgb * 0.25;
    return pow(saturate(c), 2.2);
}

/* Light of a line at a distance from its centre, bright lines are wider */
float3 beam(float3 c, float d)
{
    float3 sigma = lerp(0.22, 0.36, sqrt(c));
    return c * exp(-d * d / (2.0 * sigma * sigma));
}

float4 ps_main(float4 position : SV_Position) : SV_Target
{
    /* Curvature of the tube, -1..1 from the centre of the picture */
    float2 p = (position.xy - dest_origin) / dest_size * 2.0 - 1.0;
    p *= 1.0 + p.yx * p.yx * float2(0.020, 0.030);

    float2 border = (1.0 - abs(p)) * dest_size * 0.5;
    float  inside = saturate(min(border.x, border.y) + 0.5);

    float3 s = float3(p * 0.5 + 0.5, 1.0);
    float  u = dot(s, map_u.xyz);
    float  y = dot(s, map_v.xyz) * lines - 0.5;
    float  n = floor(y);
    float  f = y - n;

    float3 above = raster_line(u, n);
    float3 below = raster_line(u, n + 1.0);

    /* Scanlines need some pixels per line, otherwise there would be moire */
    float  scanlines = smoothstep(1.5, 3.0, pixels_per_line);
    float3 light = lerp(lerp(above, below, f),
                        (beam(above, f) + beam(below, 1.0 - f)) * 1.2,
                        scanlines);

    /* Phosphor stripes of an aperture grille, with the brightness restored */
    float  stripe = fmod(floor((rotated > 0.5 ? position.y : position.x) / mask_stripe), 3.0);
    float3 mask = float3(stripe < 0.5 ? 1.0 : 0.7,
                         stripe > 0.5 && stripe < 1.5 ? 1.0 : 0.7,
                         stripe > 1.5 ? 1.0 : 0.7);
    light *= mask * 1.25;

    /* Slightly darker towards the corners */
    light *= 1.0 - 0.08 * dot(p, p);

    return float4(pow(saturate(light), 1.0 / 2.2) * inside, 1.0);
}
)hlsl";

#endif
