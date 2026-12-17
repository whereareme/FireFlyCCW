"""Mapping shared by the Windows builder and the component manager."""

# Full installations upgraded from v0.3.7 have RECORD files but no components.json.
# Pin the independently verified v0.4.0 archives for that exact Qt distribution.
LEGACY_QT_VERSION = "6.10.3"
LEGACY_ARCHIVES = {
    "3d": (12942814, "4c871291a0fef67522c988a9f94c495ec7fa42fad3d34babc543faf413e57a43"),
    "bluetooth": (505272, "8b749f52d77bb9301b394e0f8b3ca490660f2137483411dbb58a23425b1c9f25"),
    "charts": (2045338, "fbc9d13ad4f025e5738f4450852b449d925b21ecf957710ed050ef49076f7958"),
    "dev": (10402923, "2171fea7425bc0d0d0ddfe085d44de2e95b97d10b52e0c85e0d45d15d44d1e2e"),
    "languages": (14398511, "06995b46b1e07361e11c01b4fe07843127ef3a2b224c68e274e5369f2e095b22"),
    "maps": (1331032, "e4da280cef20aacdaff79eacda61468ff5b9b5ede87498d367e9de8ce0d7c5df"),
    "pdf": (3308964, "13045debe6242b4afa261fb1bdff28254f37f8d0b3ee52ffae556fff39bf3c4e"),
    "qml": (17865374, "d0cb4c2ca475caa468a3f25debeee78e634c5295ec07c92f30c1cbd3577e2f71"),
    "serial": (588603, "b50c8eb948360fb83cbf6a370415f8d04ca9d1c03e3edfca7a3fd3e1c2d8b875"),
}


def component(name: str) -> str | None:
    # Keep native libraries used indirectly by WebEngine, including Positioning,
    # Quick, Qml, OpenGL and PrintSupport. Only their optional clients move.
    if name.startswith("resources/") and ".debug." in name:
        return None
    if name.startswith("translations/"):
        if name.endswith(("_zh_CN.qm", "_zh_TW.qm", "_en.qm", "/en-US.pak", "/zh-CN.pak", "/zh-TW.pak")):
            return "base"
        return "languages"
    if name.endswith((".lib", ".pyi")) or name.startswith((
        "include/", "lib/", "glue/", "doc/", "typesystems/", "metatypes/", "scripts/",
        "plugins/designer/", "designer.exe", "assistant.exe", "linguist.exe", "uic.exe",
        "rcc.exe", "lrelease.exe", "lupdate.exe", "QtDesigner", "Qt6Designer", "Qt6Help", "QtHelp",
        "QtUiTools", "plugins/sqldrivers/",
    )):
        return "dev"
    if name.startswith(("Qt6Pdf", "QtPdf", "plugins/imageformats/qpdf.", "qml/QtQuick/Pdf/")):
        return "pdf"
    if name.startswith(("QtBluetooth.", "Qt6Bluetooth.")):
        return "bluetooth"
    if name == "Qt6SerialPort.dll":  # Also required by the NMEA positioning plugin.
        return "base"
    if name.startswith(("QtSerial", "Qt6Serial", "plugins/canbus/")):
        return "serial"
    if name.startswith(("Qt6Location", "QtLocation", "QtPositioning", "Qt6PositioningQuick",
                        "plugins/geoservices/", "plugins/position/", "qml/QtLocation/", "qml/QtPositioning/")):
        return "maps"
    if name.startswith(("QtCharts", "Qt6Charts", "QtDataVisualization", "Qt6DataVisualization",
                        "qml/QtCharts/", "qml/QtDataVisualization/")):
        return "charts"
    if name.startswith(("Qt3D", "Qt63D", "QtGraphs", "Qt6Graphs", "qml/QtGraphs/", "Qt6Quick3D", "QtQuick3D", "balsam", "qml/Qt3D/",
                        "qml/QtQuick3D/", "qml/QtQuick/Scene", "plugins/assetimporters/",
                        "plugins/geometryloaders/", "plugins/renderers/", "plugins/renderplugins/",
                        "plugins/sceneparsers/", "plugins/qmltooling/qmldbg_quick3dprofiler.")):
        return "3d"
    if name.startswith(("qml/", "qmlcachegen", "qmlformat", "qmlimportscanner", "qmllint", "qmlls",
                        "qmltyperegistrar", "qsb.exe", "svgtoqml", "plugins/qmllint/", "plugins/qmltooling/",
                        "Qt6QmlCompiler", "Qt6QuickControls", "Qt6QuickDialogs", "Qt6QuickTemplates",
                        "Qt6QuickVectorImage", "QtQuickControls", "QtQuickTest", "Qt6QuickTest",
                        "Qt6Labs", "Qt6VirtualKeyboard", "plugins/platforminputcontexts/")):
        return "qml"
    return "base"
