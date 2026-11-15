"""Audio bridge endpoints beyond the original /api/audio, /api/audio/send and /api/audio/stop (app.py)."""
import asyncio

from fastapi import APIRouter, HTTPException

from . import audio

router = APIRouter()


@router.get("/api/audio/devices")
async def audio_devices():
    return await asyncio.to_thread(audio.devices)


@router.post("/api/audio/settings")
async def audio_settings(body: dict):
    return await asyncio.to_thread(audio.update_settings, body)


@router.post("/api/audio/{kind}/start")
async def audio_start(kind: str, body: dict):
    if kind not in audio.KINDS:
        raise HTTPException(404, kind)
    await asyncio.to_thread(audio.start, kind, body["peer"])
    await asyncio.sleep(0.5)
    return audio.state


@router.post("/api/audio/{kind}/stop")
async def audio_stop_kind(kind: str):
    if kind not in audio.KINDS:
        raise HTTPException(404, kind)
    await asyncio.to_thread(audio.stop, kind)
    return audio.state


@router.post("/api/audio/cable/install")
async def audio_cable_install():
    return audio.install_cable()
