# PyInstaller recipe for Notetaker.app  (used by build_dmg.command)
# -*- mode: python ; coding: utf-8 -*-

a = Analysis(
    ["notetaker.py"],
    pathex=["."],
    datas=[("meetings.html", ".")],
    hiddenimports=[
        "ui_server", "native_window", "hotkey_mac", "url_links", "WebKit",
        "pynput.keyboard._darwin", "pynput.mouse._darwin", "pynput._util.darwin",
        "AppKit", "Foundation", "Quartz", "objc",
    ],
    excludes=["tkinter", "matplotlib", "PIL", "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Notetaker",
    console=False,
    argv_emulation=False,
    codesign_identity=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Notetaker")
app = BUNDLE(
    coll,
    name="Notetaker.app",
    icon="assets/Notetaker.icns",
    bundle_identifier="in.notetaker.app",
    version="1.0.0",
    info_plist={
        "CFBundleName": "Notetaker",
        "CFBundleDisplayName": "Notetaker",
        "CFBundleShortVersionString": "1.0.0",
        "LSUIElement": True,
        "CFBundleURLTypes": [{"CFBundleURLName": "in.notetaker.app",
                              "CFBundleURLSchemes": ["notetaker"]}],   # notetaker://toggle etc.                    # menu-bar app: no Dock icon
        "LSMinimumSystemVersion": "11.0",
        "NSHighResolutionCapable": True,
        "NSMicrophoneUsageDescription":
            "Notetaker records your meetings so it can write notes for you.",
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},  # the window loads 127.0.0.1
        "NSAppleEventsUsageDescription":
            "Notetaker uses this only to add itself to your login items.",
    },
)
