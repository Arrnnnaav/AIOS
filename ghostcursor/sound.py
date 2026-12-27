"""The speakers' volume, read and set through Windows (D217). No key is
pressed, so "mute" is muted whatever it was before."""

from __future__ import annotations

from ctypes import POINTER, c_float, c_int, c_void_p

import comtypes
from comtypes import CLSCTX_ALL, COMMETHOD, GUID, HRESULT, IUnknown
from ctypes.wintypes import DWORD

from ghostcursor.loopback import _ENUMERATOR, IMMDeviceEnumerator


class IAudioEndpointVolume(IUnknown):
    _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
    _methods_ = [
        COMMETHOD([], HRESULT, "RegisterControlChangeNotify", (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "GetChannelCount", (["out"], POINTER(DWORD))),
        COMMETHOD([], HRESULT, "SetMasterVolumeLevel", (["in"], c_float), (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar", (["in"], c_float), (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], POINTER(c_float))),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], POINTER(c_float))),
        COMMETHOD([], HRESULT, "SetChannelVolumeLevel", (["in"], DWORD), (["in"], c_float), (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar", (["in"], DWORD), (["in"], c_float), (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "GetChannelVolumeLevel", (["in"], DWORD), (["out"], POINTER(c_float))),
        COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar", (["in"], DWORD), (["out"], POINTER(c_float))),
        COMMETHOD([], HRESULT, "SetMute", (["in"], c_int), (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(c_int))),
    ]


def _speakers():
    comtypes.CoInitialize()
    devices = comtypes.CoCreateInstance(_ENUMERATOR, IMMDeviceEnumerator, CLSCTX_ALL)
    speakers = devices.GetDefaultAudioEndpoint(0, 1)  # eRender, eMultimedia
    return speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None).QueryInterface(IAudioEndpointVolume)


def change(*, to: int | None = None, by: int = 0, mute: bool | None = None) -> str:
    """Set it and say what it is now."""

    try:
        speakers = _speakers()
        if mute is not None:
            speakers.SetMute(int(mute), None)
        else:
            now = round(speakers.GetMasterVolumeLevelScalar() * 100)
            speakers.SetMasterVolumeLevelScalar(max(0, min(100, now + by if to is None else to)) / 100, None)
            speakers.SetMute(0, None)
        if speakers.GetMute():
            return "The sound is off."
        return f"The volume is {round(speakers.GetMasterVolumeLevelScalar() * 100)}%."
    except (OSError, comtypes.COMError):
        raise ValueError("Windows has no speaker to change.") from None
