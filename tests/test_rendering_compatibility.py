"""Startup rendering preferences, DXGI adapter selection, and clean desktop restarts."""

import ctypes
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PySide6.QtWidgets import QApplication

from fireflyccw import desktop
from fireflyccw.preferences import PreferencesBridge, read_saved_rendering_mode


FLAGS = "QTWEBENGINE_CHROMIUM_FLAGS"
SOFTWARE = "--disable-gpu-compositing"


def test_missing_preferences_do_not_create_an_application_or_file(tmp_path):
    app = QApplication.instance()
    assert read_saved_rendering_mode(tmp_path) == "auto"
    assert QApplication.instance() is app
    assert not (tmp_path / "preferences.ini").exists()


@pytest.mark.parametrize(("contents", "expected"), [
    ("[General]\nrendering_mode=auto", "auto"),
    ("\ufeff[General]\r\nrendering_mode=compatible\r\n", "compatible"),
    ("rendering_mode = hardware", "hardware"),
    ("[Other]\nrendering_mode=hardware\n[General]\nrendering_mode=compatible", "compatible"),
    ("[General]\ntheme=dark\n[Other]\nrendering_mode=hardware", "auto"),
    ("[General]\nrendering_mode=software", "auto"),
    ("[General]\nrendering_mode=", "auto"),
])
def test_read_saved_rendering_mode(tmp_path, contents, expected):
    (tmp_path / "preferences.ini").write_bytes(contents.encode("utf-8"))
    assert read_saved_rendering_mode(tmp_path) == expected


def test_unreadable_ini_falls_back_to_auto(tmp_path):
    (tmp_path / "preferences.ini").write_bytes(b"[General]\nrendering_mode=\xff")
    assert read_saved_rendering_mode(tmp_path) == "auto"


@pytest.mark.parametrize("mode", ["auto", "compatible", "hardware"])
def test_rendering_mode_round_trip(tmp_path, mode):
    bridge = PreferencesBridge(None, root=tmp_path)
    assert bridge.current()["rendering_mode"] == "auto"
    changed = []
    bridge.changed.connect(lambda raw: changed.append(json.loads(raw)))
    result = json.loads(bridge.setValue("rendering_mode", mode))
    assert result["ok"] is True
    assert result["message"] == "渲染模式已保存，重启应用后生效。"
    assert result["preferences"]["rendering_mode"] == mode
    assert changed == [result["preferences"]]
    assert f"rendering_mode={mode}" in (tmp_path / "preferences.ini").read_text(encoding="utf-8")
    assert read_saved_rendering_mode(tmp_path) == mode
    assert PreferencesBridge(None, root=tmp_path).current()["rendering_mode"] == mode


def test_invalid_rendering_mode_is_not_saved_or_emitted(tmp_path):
    bridge = PreferencesBridge(None, root=tmp_path)
    bridge.settings.setValue("rendering_mode", "obsolete")
    assert bridge.current()["rendering_mode"] == "auto"
    bridge.setValue("rendering_mode", "hardware")
    changed = Mock()
    bridge.changed.connect(changed)
    for invalid in ("", "software", "AUTO", None, True):
        result = json.loads(bridge.setValue("rendering_mode", invalid))
        assert result["ok"] is False
        assert "渲染模式" in result["message"]
        assert result["preferences"]["rendering_mode"] == "hardware"
    changed.assert_not_called()
    assert read_saved_rendering_mode(tmp_path) == "hardware"


def test_repeated_theme_colors_skip_writes_and_repaints(tmp_path):
    bridge = PreferencesBridge(None, root=tmp_path)
    palette, changed = Mock(), Mock()
    bridge.paletteChanged.connect(palette)
    bridge.changed.connect(changed)
    saved = json.loads(bridge.setThemeColors('{"firefly_theme":"sam","custom_accent":"#abcdef"}'))
    assert saved["ok"] is True
    with patch.object(bridge.settings, "sync") as sync, patch.object(bridge.settings, "setValue") as write:
        result = json.loads(bridge.setThemeColors('{"custom_accent":"#ABCDEF"}'))
        assert result["ok"] is True
        assert result["message"] == "配色已保存并生效。"
        assert result["preferences"] == bridge.current()
        write.assert_not_called()
        sync.assert_not_called()
    palette.assert_called_once()
    changed.assert_called_once()


@pytest.fixture
def windows_env(monkeypatch):
    env = {}
    monkeypatch.setattr(desktop, "os", SimpleNamespace(name="nt", environ=env))
    return env


@pytest.mark.parametrize(("mode", "hybrid", "software"), [
    ("auto", False, False),
    ("auto", True, True),
    ("compatible", False, True),
    ("hardware", True, False),
    ("invalid", True, True),
])
def test_windows_compositor_preserves_webgl(windows_env, mode, hybrid, software):
    with patch.object(desktop, "_detect_hybrid_gpu_windows") as detect:
        merged = desktop._configure_webengine_memory(rendering_mode=mode, hybrid_gpu=hybrid)
        assert desktop._configure_webengine_memory(rendering_mode=mode, hybrid_gpu=hybrid) == merged
        detect.assert_not_called()
    assert windows_env[FLAGS] == merged
    assert merged.split().count(SOFTWARE) == int(software)
    assert "--disable-direct-composition" not in merged
    assert "--disable-gpu" not in merged.split()
    assert "--disable-webgl" not in merged


@pytest.mark.parametrize("hybrid", [False, True])
def test_auto_uses_dxgi_when_no_hint_is_supplied(windows_env, hybrid):
    with patch.object(desktop, "_detect_hybrid_gpu_windows", return_value=hybrid) as detect:
        assert (SOFTWARE in desktop._configure_webengine_memory()) is hybrid
        detect.assert_called_once_with()


@pytest.mark.parametrize("override", [
    "--enable-gpu-compositing", "--disable-gpu", "--disable-gpu=1", SOFTWARE,
])
def test_external_flags_take_precedence(windows_env, override):
    windows_env[FLAGS] = f"--custom-flag {override}"
    with patch.object(desktop, "_detect_hybrid_gpu_windows") as detect:
        merged = desktop._configure_webengine_memory()
        assert desktop._configure_webengine_memory(rendering_mode="compatible") == merged
        detect.assert_not_called()
    assert merged.startswith(f"--custom-flag {override}")
    assert merged.split().count(SOFTWARE) == int(override == SOFTWARE)


def test_non_windows_skips_dxgi_and_compositing_override(monkeypatch):
    monkeypatch.setattr(desktop, "os", SimpleNamespace(name="posix", environ={}))
    assert desktop._detect_hybrid_gpu_windows() is False
    with patch.object(desktop, "_detect_hybrid_gpu_windows") as detect:
        assert SOFTWARE not in desktop._configure_webengine_memory()
        assert SOFTWARE not in desktop._configure_webengine_memory(rendering_mode="compatible")
        detect.assert_not_called()


def test_restore_render_env_distinguishes_unset_empty_and_set():
    original = {FLAGS: None, "QSG_RHI_BACKEND": "d3d11", "QT_QUICK_BACKEND": ""}
    env = {key: "injected" for key in desktop._RENDER_ENV_KEYS}
    env["OTHER"] = "keep"
    assert desktop._restore_render_env(env, original) == {
        "QSG_RHI_BACKEND": "d3d11", "QT_QUICK_BACKEND": "", "OTHER": "keep",
    }


def test_restart_from_compatible_to_hardware_uses_original_flags(tmp_path, windows_env, monkeypatch):
    from fireflyccw.conversation import window

    windows_env[FLAGS] = "--custom-flag"
    bridge = PreferencesBridge(None, root=tmp_path)
    bridge.setValue("rendering_mode", "compatible")

    def create_app(args):
        assert SOFTWARE in windows_env[FLAGS]
        windows_env["QT_QUICK_BACKEND"] = "temporary"
        bridge.setValue("rendering_mode", "hardware")
        return Mock(**{"exec.return_value": 0})

    monkeypatch.setattr(desktop, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(desktop, "QApplication", Mock(side_effect=create_app))
    monkeypatch.setattr(desktop, "QIcon", Mock())
    monkeypatch.setattr(desktop, "_configure_webengine_profile", Mock())
    monkeypatch.setattr(desktop, "AssetServer", Mock())
    monkeypatch.setattr(desktop, "Live2DWindow", Mock(return_value=Mock(restart_requested=True)))
    monkeypatch.setattr(window, "ConversationWindow", Mock())
    with patch.object(desktop.subprocess, "Popen") as launch, patch.object(
        desktop, "_detect_hybrid_gpu_windows"
    ) as detect:
        assert desktop.run_desktop() == 0
        launch.assert_called_once()
        child_env = launch.call_args.kwargs["env"]
        assert child_env == {FLAGS: "--custom-flag"}
        desktop.os.environ = child_env
        mode = read_saved_rendering_mode(tmp_path)
        assert mode == "hardware"
        assert SOFTWARE not in desktop._configure_webengine_memory(rendering_mode=mode)
        detect.assert_not_called()


def test_dxgi_detection_on_host_returns_bool():
    assert isinstance(desktop._detect_hybrid_gpu_windows(), bool)


@pytest.mark.parametrize(("adapters", "expected"), [
    ([(0x10DE, 1, 0)] * 3 + [(0x1414, 2, 0x2)], False),  # One GPU, three LUIDs.
    ([(0x8086, 1, 0), (0x10DE, 1, 0)], True),  # Different vendors, same device ID.
    ([(0x1002, 1, 0), (0x1002, 2, 0)], True),  # AMD iGPU and dGPU.
    ([(0x8086, 1, 0), (0x1414, 2, 0)], False),  # Unflagged Microsoft renderer.
    ([(0x8086, 1, 0), (0x10DE, 2, 0x2)], False),  # DXGI_ADAPTER_FLAG_SOFTWARE.
    ([(0x8086, 1, 0), (0, 2, 0)], False),  # Missing vendor ID.
    ([(0x8086, 1, 0), None], False),  # GetDesc1 fails after acquiring an adapter.
])
def test_dxgi_filters_and_releases_adapters(windows_env, monkeypatch, adapters, expected):
    released = []

    def create_factory(iid, out):
        out._obj.value = 100
        return 0

    def enum_adapters(factory, index, out):
        if index == len(adapters):
            return 0x887A0002
        out._obj.value = index + 1
        return 0

    def get_desc(adapter, out):
        info = adapters[adapter.value - 1]
        if info is None:
            raise OSError("GetDesc1 failed")
        desc = out._obj
        desc.VendorId, desc.DeviceId, desc.Flags = info
        desc.AdapterLuid.LowPart = adapter.value
        return 0

    methods = {
        (2, "Release"): lambda pointer: released.append(pointer.value),
        (12, "EnumAdapters1"): enum_adapters,
        (10, "GetDesc1"): get_desc,
    }
    api = SimpleNamespace(**vars(ctypes))
    api.WinDLL = lambda name: SimpleNamespace(CreateDXGIFactory1=create_factory)
    api.WINFUNCTYPE = lambda *types: lambda slot, name: methods[slot, name]
    monkeypatch.setattr(desktop, "ctypes", api)
    assert desktop._detect_hybrid_gpu_windows() is expected
    assert released == [*range(1, len(adapters) + 1), 100]
