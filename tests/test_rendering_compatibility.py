"""Startup rendering preferences, DXGI adapter selection, and clean desktop restarts."""

import ctypes
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PySide6.QtWidgets import QApplication

from fireflyccw import desktop, preferences, runtime
from fireflyccw.preferences import PreferencesBridge, read_saved_rendering_mode


FLAGS = "QTWEBENGINE_CHROMIUM_FLAGS"
SOFTWARE = "--disable-gpu-compositing"
RHI = "QSG_RHI_BACKEND"
QUICK = "QT_QUICK_BACKEND"
MODES = ("auto", "compatible", "d3d11_compatible", "hardware")


def test_missing_preferences_do_not_create_an_application_or_file(tmp_path):
    app = QApplication.instance()
    assert read_saved_rendering_mode(tmp_path) == "auto"
    assert QApplication.instance() is app
    assert not (tmp_path / "preferences.ini").exists()


@pytest.mark.parametrize(("contents", "expected"), [
    ("[General]\nrendering_mode=auto", "auto"),
    ("\ufeff[General]\r\nrendering_mode=compatible\r\n", "compatible"),
    ("[General]\nrendering_mode=d3d11_compatible", "d3d11_compatible"),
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


@pytest.mark.parametrize("mode", MODES)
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
        assert result["message"] == "渲染模式无效，请选择自动、兼容、D3D11 兼容或硬件模式。"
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


@pytest.mark.parametrize(("mode", "hybrid", "hardware", "direct_comp_off", "software", "opengl"), [
    ("auto", False, True, True, False, False),
    ("auto", False, False, True, False, False),
    ("auto", True, None, True, False, False),
    ("auto", True, False, True, False, False),
    ("compatible", False, False, False, True, True),
    ("d3d11_compatible", True, True, False, True, False),
    ("hardware", True, True, False, False, False),
    ("invalid", True, None, True, False, False),
])
def test_windows_compositor_preserves_webgl(windows_env, mode, hybrid, hardware, direct_comp_off, software, opengl):
    options = dict(rendering_mode=mode, hybrid_gpu=hybrid, has_hardware_gpu=hardware)
    with patch.object(desktop, "_enumerate_hardware_gpus_windows") as detect:
        merged = desktop._configure_webengine_memory(**options)
        initial_env = windows_env.copy()
        assert desktop._configure_webengine_memory(**options) == merged
        assert windows_env == initial_env
        detect.assert_not_called()
    assert windows_env == ({FLAGS: merged, RHI: "opengl"} if opengl else {FLAGS: merged})
    assert merged.split().count(SOFTWARE) == int(software)
    assert merged.split().count("--disable-direct-composition") == int(direct_comp_off)
    assert "--disable-gpu" not in merged.split()
    assert "--disable-webgl" not in merged
    assert "--use-angle=gl" not in merged


@pytest.mark.parametrize("override", [
    "--enable-direct-composition", "--disable-direct-composition",
])
def test_auto_respects_external_direct_composition_override(windows_env, override):
    windows_env[FLAGS] = f"--custom-flag {override}"
    merged = desktop._configure_webengine_memory(rendering_mode="auto")
    assert merged.startswith(f"--custom-flag {override}")
    assert merged.split().count("--disable-direct-composition") == int(override == "--disable-direct-composition")
    assert SOFTWARE not in merged.split()
    assert RHI not in windows_env


@pytest.mark.parametrize("override", [
    "--enable-gpu-compositing", "--disable-gpu", "--disable-gpu=1", SOFTWARE,
])
def test_external_flags_take_precedence(windows_env, override):
    windows_env[FLAGS] = f"--custom-flag {override}"
    with patch.object(desktop, "_enumerate_hardware_gpus_windows") as detect:
        merged = desktop._configure_webengine_memory(rendering_mode="compatible", has_hardware_gpu=True)
        assert desktop._configure_webengine_memory(rendering_mode="d3d11_compatible") == merged
        detect.assert_not_called()
    assert merged.startswith(f"--custom-flag {override}")
    assert merged.split().count(SOFTWARE) == int(override == SOFTWARE)
    assert windows_env[RHI] == "opengl"


@pytest.mark.parametrize("overrides", [{RHI: "d3d11"}, {QUICK: "software"}, {RHI: " ", QUICK: " "}])
def test_qt_backend_overrides_are_independent_of_chromium(windows_env, overrides):
    windows_env.update(overrides)
    with patch.object(desktop, "_enumerate_hardware_gpus_windows") as detect:
        merged = desktop._configure_webengine_memory(rendering_mode="compatible", has_hardware_gpu=True)
        detect.assert_not_called()
    assert SOFTWARE in merged.split()
    expected = overrides if any(value.strip() for value in overrides.values()) else {RHI: "opengl", QUICK: " "}
    assert windows_env == {**expected, FLAGS: merged}


def test_non_windows_skips_dxgi_and_compositing_override(monkeypatch):
    monkeypatch.setattr(desktop, "os", SimpleNamespace(name="posix", environ={}))
    assert desktop._enumerate_hardware_gpus_windows() is None
    assert desktop._detect_hybrid_gpu_windows() is False
    assert desktop._has_hardware_gpu_windows() is False
    with patch.object(desktop, "_enumerate_hardware_gpus_windows") as detect:
        for mode in MODES:
            assert SOFTWARE not in desktop._configure_webengine_memory(rendering_mode=mode)
            assert RHI not in desktop.os.environ
        detect.assert_not_called()


def test_restore_render_env_distinguishes_unset_empty_and_set():
    assert desktop._RENDER_ENV_KEYS == (FLAGS, RHI, QUICK)
    original = {FLAGS: None, "QSG_RHI_BACKEND": "d3d11", "QT_QUICK_BACKEND": ""}
    env = {key: "injected" for key in desktop._RENDER_ENV_KEYS}
    env["OTHER"] = "keep"
    assert desktop._restore_render_env(env, original) == {
        "QSG_RHI_BACKEND": "d3d11", "QT_QUICK_BACKEND": "", "OTHER": "keep",
    }


def test_configure_paths_refreshes_imported_window_modules(tmp_path):
    from fireflyccw.conversation import window

    original = runtime.PROJECT_ROOT
    try:
        runtime.configure_paths({"FIREFLY_DATA_DIR": str(tmp_path)})
        assert desktop.PROJECT_ROOT == tmp_path
        assert desktop.DATA_ROOT == preferences.DATA_ROOT == window.DATA_ROOT == tmp_path / ".fireflycw"
    finally:
        runtime.configure_paths({"FIREFLY_DATA_DIR": str(original)})


@pytest.mark.parametrize("initial", ["compatible"])
@pytest.mark.parametrize("target", ["auto", "hardware", "d3d11_compatible"])
def test_restart_uses_original_render_environment(tmp_path, windows_env, monkeypatch, initial, target):
    from fireflyccw.conversation import window

    windows_env[FLAGS] = "--custom-flag"
    bridge = PreferencesBridge(None, root=tmp_path)
    bridge.setValue("rendering_mode", initial)

    def create_app(args):
        assert SOFTWARE in windows_env[FLAGS]
        assert windows_env[RHI] == "opengl"
        windows_env["QT_QUICK_BACKEND"] = "temporary"
        bridge.setValue("rendering_mode", target)
        return Mock(**{"exec.return_value": 0})

    monkeypatch.setattr(desktop, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(desktop, "QApplication", Mock(side_effect=create_app))
    monkeypatch.setattr(desktop, "QIcon", Mock())
    monkeypatch.setattr(desktop, "_configure_webengine_profile", Mock())
    monkeypatch.setattr(desktop, "AssetServer", Mock())
    monkeypatch.setattr(desktop, "Live2DWindow", Mock(return_value=Mock(restart_requested=True)))
    monkeypatch.setattr(window, "ConversationWindow", Mock())
    with patch.object(desktop.subprocess, "Popen") as launch:
        assert desktop.run_desktop() == 0
        desktop.Live2DWindow.assert_called_once_with(
            desktop.AssetServer.return_value.url, check=False, screenshot=None, data_root=tmp_path,
        )
        window.ConversationWindow.assert_called_once_with(root=tmp_path, desktop=desktop.Live2DWindow.return_value)
        launch.assert_called_once()
        child_env = launch.call_args.kwargs["env"]
        assert child_env == {FLAGS: "--custom-flag"}
        desktop.os.environ = child_env
        mode = read_saved_rendering_mode(tmp_path)
        assert mode == target
        merged = desktop._configure_webengine_memory(rendering_mode=mode)
        assert (SOFTWARE in merged.split()) == (target == "d3d11_compatible")
        assert ("--disable-direct-composition" in merged.split()) == (target == "auto")
        assert RHI not in child_env


def test_dxgi_detection_on_host_returns_bool():
    assert isinstance(desktop._detect_hybrid_gpu_windows(), bool)
    assert isinstance(desktop._has_hardware_gpu_windows(), bool)


@pytest.mark.parametrize(("adapters", "expected"), [
    ([], set()),
    ([(0x1414, 1, 0), (0x10DE, 2, 0x2), (0, 3, 0)], set()),
    ([(0x10DE, 1, 0)] * 3 + [(0x1414, 2, 0x2)], {(0x10DE, 1)}),  # One GPU, three LUIDs.
    ([(0x8086, 1, 0), (0x10DE, 1, 0)], {(0x8086, 1), (0x10DE, 1)}),
    ([(0x1002, 1, 0), (0x1002, 2, 0)], {(0x1002, 1), (0x1002, 2)}),
    ([(0x8086, 1, 0), (0x1414, 2, 0)], {(0x8086, 1)}),  # Unflagged Microsoft renderer.
    ([(0x8086, 1, 0), (0x10DE, 2, 0x2)], {(0x8086, 1)}),  # DXGI_ADAPTER_FLAG_SOFTWARE.
    ([(0x8086, 1, 0), (0, 2, 0)], {(0x8086, 1)}),  # Missing vendor ID.
    ([(0x8086, 1, 0), None], None),  # GetDesc1 fails after acquiring an adapter.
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
    release_order = [*range(1, len(adapters) + 1), 100]
    assert desktop._enumerate_hardware_gpus_windows() == expected
    assert released == release_order
    released.clear()
    assert desktop._detect_hybrid_gpu_windows() is (len(expected or ()) >= 2)
    assert released == release_order
    released.clear()
    assert desktop._has_hardware_gpu_windows() is bool(expected)
    assert released == release_order
