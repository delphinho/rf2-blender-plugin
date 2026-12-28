# SPDX-License-Identifier: GPL-3.0-or-later
"""Small DXT5 (BC3) writer with mipmaps, numpy only. Made for data maps with few active channels."""

import os
import struct

import numpy as np


def _blocks(img):
    h, w = img.shape[:2]
    return img.reshape(h // 4, 4, w // 4, 4, 4).swapaxes(1, 2).reshape(-1, 16, 4)


def _encode(b):
    """(n, 16, 4) uint8 -> (n, 16) uint8"""
    n = len(b)
    out = np.zeros((n, 16), np.uint8)
    a = b[..., 3].astype(np.int32)
    hi, lo = a.max(1), a.min(1)
    out[:, 0], out[:, 1] = hi, lo
    rng = np.maximum(hi - lo, 1)[:, None]
    t = ((hi[:, None] - a) * 14 + rng) // (2 * rng)              # 0 = a0 ... 7 = a1
    idx = np.where(t == 0, 0, np.where(t >= 7, 1, t + 1)).astype(np.uint64)
    bits = np.zeros(n, np.uint64)
    for i in range(16):
        bits |= idx[:, i] << np.uint64(3 * i)
    for k in range(6):
        out[:, 2 + k] = (bits >> np.uint64(8 * k)) & np.uint64(255)

    c = b[..., :3].astype(np.float32)
    mean = c.mean(1)
    d = c - mean[:, None]
    cov = np.einsum("nij,nik->njk", d, d)
    # end points on the main direction of the block's colours (dust and rubber vary independently)
    ax = cov[np.arange(n), np.einsum("njj->nj", cov).argmax(1)]
    for _ in range(4):
        ax = np.einsum("njk,nk->nj", cov, ax)
        ax /= np.maximum(np.abs(ax).max(1), 1e-6)[:, None]
    ax /= np.maximum(np.linalg.norm(ax, axis=1), 1e-6)[:, None]
    t = np.einsum("nij,nj->ni", d, ax)
    e0 = np.clip(mean + ax * t.max(1)[:, None], 0, 255)
    e1 = np.clip(mean + ax * t.min(1)[:, None], 0, 255)

    def q565(e):
        r, g, bl = (np.round(e[:, 0] * 31 / 255).astype(np.uint16), np.round(e[:, 1] * 63 / 255).astype(np.uint16),
                    np.round(e[:, 2] * 31 / 255).astype(np.uint16))
        back = np.stack([(r << 3) | (r >> 2), (g << 2) | (g >> 4), (bl << 3) | (bl >> 2)], 1).astype(np.float32)
        return (r << 11) | (g << 5) | bl, back
    q0, p0 = q565(e0)
    q1, p1 = q565(e1)
    ax = p0 - p1
    ln = np.maximum((ax * ax).sum(1), 1e-6)[:, None]
    lv = np.clip(np.round(((c - p1[:, None]) * ax[:, None]).sum(2) / ln * 3), 0, 3).astype(np.int64)
    idx = np.array([1, 3, 2, 0], np.uint32)[lv]
    word = np.zeros(n, np.uint32)
    for i in range(16):
        word |= idx[:, i] << np.uint32(2 * i)
    out[:, 8], out[:, 9], out[:, 10], out[:, 11] = q0 & 255, q0 >> 8, q1 & 255, q1 >> 8
    for k in range(4):
        out[:, 12 + k] = (word >> np.uint32(8 * k)) & 255
    return out


def encode(img, step=None):
    b = _blocks(img)
    flat = (b == b[:, :1]).all((1, 2))
    out = np.empty((len(b), 16), np.uint8)
    # constant blocks (most of the map): encode every different colour once
    f = np.nonzero(flat)[0]
    if len(f):
        key = b[f, 0].copy().view(np.uint32).ravel()
        uni, inv = np.unique(key, return_inverse=True)
        px = uni.view(np.uint8).reshape(-1, 1, 4).repeat(16, 1)
        out[f] = _encode(px)[inv.ravel()]
    rest = np.nonzero(~flat)[0]
    for i in range(0, len(rest), 65536):
        part = rest[i:i + 65536]
        out[part] = _encode(b[part])
        if step:
            step()
    return out.tobytes()


def write(path, img, step=None):
    """img: square uint8 RGBA, power of two, first row = top of the texture"""
    n = img.shape[0]
    if img.shape != (n, n, 4) or n & (n - 1) or n < 4:
        raise ValueError("square power of two texture expected")
    levels = n.bit_length()
    head = (b"DDS " + struct.pack("<7I", 124, 0xA1007, n, n, n * n, 0, levels) + b"\0" * 44
            + struct.pack("<2I4s5I", 32, 4, b"DXT5", 0, 0, 0, 0, 0) + struct.pack("<5I", 0x401008, 0, 0, 0, 0))
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(head)
        while True:
            s = img.shape[0]
            fh.write(encode(img if s >= 4 else np.repeat(np.repeat(img, 4 // s, 0), 4 // s, 1), step))
            if s == 1:
                break
            q = img.astype(np.uint16)
            img = ((q[0::2, 0::2] + q[1::2, 0::2] + q[0::2, 1::2] + q[1::2, 1::2] + 2) >> 2).astype(np.uint8)
    os.replace(tmp, path)
