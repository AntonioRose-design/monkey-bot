"""OpenCV (cv2) health verification.

Bundle 2026-12-24 18:19Z: Daily Quest died with
``AttributeError: module 'cv2' has no attribute
'connectedComponentsWithStats'`` -- a broken/partial cv2 install (GUI
build shadowing headless, or a stub) must degrade to the Pillow
fallback, never crash a routine. The installer runs this module after
pip install so a broken cv2 is caught at install time, not mid-routine.
"""
from __future__ import annotations

REQUIRED_CV2_ATTRS = (
    "connectedComponentsWithStats",
    "matchTemplate",
    "cvtColor",
    "resize",
    "imread",
    "minMaxLoc",
    "inRange",
    "findContours",
)


def verify_opencv(cv2_module=None) -> dict:
    """Return {ok, version, missing, error}; never raises."""
    try:
        if cv2_module is None:
            import cv2 as cv2_module  # noqa: N813
    except Exception as exc:
        return {"ok": False, "version": None, "missing": list(REQUIRED_CV2_ATTRS),
                "error": f"{type(exc).__name__}: {exc}"[:300]}
    missing = [name for name in REQUIRED_CV2_ATTRS
               if not callable(getattr(cv2_module, name, None))]
    version = getattr(cv2_module, "__version__", None)
    return {"ok": not missing, "version": version, "missing": missing,
            "error": None if not missing else
            f"cv2 {version} missing: {', '.join(missing)}"}


def opencv_usable(cv2_module=None) -> bool:
    return bool(verify_opencv(cv2_module)["ok"])


if __name__ == "__main__":
    result = verify_opencv()
    if result["ok"]:
        print(f"OpenCV ready: cv2 {result['version']} "
              "(connectedComponentsWithStats + template APIs verified).")
    else:
        print(f"OpenCV NOT usable: {result['error']}. "
              "Vision detectors will use the Pillow fallback; reinstall "
              "opencv-python-headless to restore template matching.")
        raise SystemExit(1)
