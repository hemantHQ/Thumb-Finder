from pathlib import Path

root = Path(SPECPATH).parent
build = (root / "thumb_finder" / "build_version.txt").read_text(encoding="utf-8").strip()
version = "2.0"

a = Analysis(
    [str(root / "run_app.py")],
    pathex=[str(root)],
    datas=[(str(root / "thumb_finder" / name), "thumb_finder") for name in
           ("app_icon.svg", "chevron.svg", "offline_worker.py", "build_version.txt")],
    excludes=["cv2", "numpy", "onnxruntime"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Thumb Finder",
          debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
          console=False, target_arch="arm64")
collection = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Thumb Finder")
app = BUNDLE(collection, name="Thumb Finder.app", icon=str(root / "build" / "AppIcon.icns"),
             bundle_identifier="com.thumbfinder.app",
             info_plist={"CFBundleShortVersionString": version, "CFBundleVersion": build,
                         "NSHighResolutionCapable": True})
