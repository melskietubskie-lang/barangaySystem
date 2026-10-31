"""
Download the ONNX face models used by the live pipeline.

    python download_models.py

YuNet  (face detection)  ~230 KB
SFace  (face descriptor) ~37 MB

Both come from the official OpenCV Zoo:
https://github.com/opencv/opencv_zoo
"""

import os
import sys
import urllib.request

import config

MIN_BYTES = {
    "face_detection_yunet_2023mar.onnx": 200_000,
    "face_recognition_sface_2021dec.onnx": 30_000_000,
}


def _download(url, target):
    partial = target + ".part"
    print("downloading {0} ...".format(os.path.basename(target)))
    with urllib.request.urlopen(url, timeout=60) as response:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        with open(partial, "wb") as handle:
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                handle.write(chunk)
                done += len(chunk)
                if total:
                    print("\r  {0:5.1f} / {1:5.1f} MB".format(
                        done / 1048576.0, total / 1048576.0), end="", flush=True)
    print()
    os.replace(partial, target)


def main():
    os.makedirs(config.MODEL_FOLDER, exist_ok=True)
    failed = False

    for name, url in config.MODEL_DOWNLOAD_URLS.items():
        target = os.path.join(config.MODEL_FOLDER, name)
        minimum = MIN_BYTES.get(name, 100_000)

        if os.path.isfile(target) and os.path.getsize(target) >= minimum:
            print("already present:", name)
            continue

        try:
            _download(url, target)
        except Exception as exc:
            print("FAILED to download {0}: {1}".format(name, exc))
            failed = True

    if failed:
        print("\nDownload the missing files manually into:\n  {0}".format(
            config.MODEL_FOLDER))
        return 1

    # Verify that OpenCV can actually load both models.
    try:
        import cv2

        cv2.FaceDetectorYN.create(config.YUNET_MODEL, "", (320, 320), 0.7, 0.3, 50)
        cv2.FaceRecognizerSF.create(config.SFACE_MODEL, "")
    except Exception as exc:
        print("Model verification failed:", exc)
        return 1

    print("Models verified OK in", config.MODEL_FOLDER)
    return 0


if __name__ == "__main__":
    sys.exit(main())
