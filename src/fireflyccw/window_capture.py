"""Sample a user-selected window through Windows Graphics Capture."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from datetime import timedelta

from PySide6.QtGui import QImage

logger = logging.getLogger(__name__)


class WindowCapture:
    """Keep WinRT and GPU readback on one worker, off Qt's STA thread."""

    def __init__(self):
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="window-capture")
        self._pending = None
        self._resources = ExitStack()
        self._hwnd = 0

    def _open(self, hwnd: int):
        from winrt.windows.graphics.capture import Direct3D11CaptureFramePool, GraphicsCaptureSession
        from winrt.windows.graphics.capture.interop import create_for_window
        from winrt.windows.graphics.directx import DirectXPixelFormat
        from winrt.windows.graphics.directx.direct3d11.interop import create_direct3d11_device

        if not GraphicsCaptureSession.is_supported():
            raise RuntimeError("Windows Graphics Capture unavailable")
        self._item = create_for_window(hwnd)
        self._device = create_direct3d11_device()
        self._resources.callback(self._device.close)
        self._format = DirectXPixelFormat.B8_G8_R8_A8_UINT_NORMALIZED
        self._size = self._item.size
        self._pool = Direct3D11CaptureFramePool.create_free_threaded(self._device, self._format, 2, self._size)
        self._resources.callback(self._pool.close)
        session = self._pool.create_capture_session(self._item)
        self._resources.callback(session.close)
        # Older Windows builds lack the optional update interval property.
        with suppress(AttributeError, OSError, RuntimeError):
            session.min_update_interval = timedelta(milliseconds=250)
        session.start_capture()
        self._hwnd = hwnd

    def _release(self):
        self._hwnd = 0
        self._resources.close()
        self._pool = self._device = self._item = None

    def _read(self, hwnd: int) -> QImage:
        try:
            from winrt.windows.graphics.imaging import SoftwareBitmap

            if self._hwnd != hwnd:
                self._release()
                self._open(hwnd)
            frame = self._pool.try_get_next_frame()
            if frame is None:
                return QImage()
            with frame:
                size = frame.content_size
                if size == self._size:
                    with SoftwareBitmap.create_copy_from_surface_async(frame.surface).get() as bitmap:
                        w, h = bitmap.pixel_width, bitmap.pixel_height
                        pixels = bytearray(w * h * 4)
                        bitmap.copy_to_buffer(pixels)
                        return QImage(pixels, w, h, w * 4, QImage.Format.Format_RGB32).copy()
            if size.width > 0 and size.height > 0:
                self._pool.recreate(self._device, self._format, 2, size)
                self._size = size
        except (ImportError, OSError, RuntimeError, ValueError, AttributeError):
            logger.warning("Windows window capture unavailable", exc_info=True)
            self._release()
        return QImage()

    def sample(self, hwnd: int) -> QImage:
        if self._pending is not None and not self._pending.done():
            return QImage()
        self._pending = self._executor.submit(self._read, hwnd)
        try:
            return self._pending.result(timeout=0.06)
        except TimeoutError:
            # Initialization can take longer. The next sample reads a fresh frame.
            return QImage()

    def close(self):
        self._executor.submit(self._release)
        self._executor.shutdown(wait=False)
