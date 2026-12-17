"""tools/setup_wav2lip.py - تنزيل وتجهيز Wav2Lip محليًا (مرة واحدة، ~600 ميجا).

    python tools/setup_wav2lip.py

بينزّل: torch نسخة CPU، مكتبات Wav2Lip، الكود الرسمي، والأوزان (wav2lip_gan.pth + s3fd.pth).
كل ده مجاني ومحلي. الترخيص: الكود والأوزان للاستخدام البحثي/الشخصي - راجع
README بتاع Wav2Lip قبل أي استخدام تجاري.
"""
from __future__ import annotations

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEST = os.path.join(ROOT, "tools", "Wav2Lip")
REPO = "https://github.com/Rudrabha/Wav2Lip.git"
WEIGHTS = {
    "checkpoints/wav2lip_gan.pth":
        "https://github.com/Rudrabha/Wav2Lip/releases/download/v1.0/wav2lip_gan.pth",
    "checkpoints/wav2lip.pth":
        "https://github.com/Rudrabha/Wav2Lip/releases/download/v1.0/wav2lip.pth",
    "face_detection/detection/sfd/s3fd.pth":
        "https://www.adrianbulat.com/downloads/python-fan/s3fd-619a316812.pth",
}
DEPS = [
    "torch==2.2.2", "torchvision==0.17.2", "torchaudio==2.2.2",
    "numpy==1.23.5", "scipy==1.10.1", "librosa==0.9.2", "numba==0.56.4",
    "opencv-python-headless==4.8.1.78", "tqdm", "soundfile",
]


def run(cmd, cwd=None, quiet=False):
    print("  $", " ".join(str(c) for c in cmd))
    cp = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = (cp.stdout or b"").decode("utf-8", "replace")
    if cp.returncode != 0:
        print(out[-1500:])
        raise SystemExit(f"فشل: {cmd[0]}")
    if not quiet and out.strip():
        print("   ", out.strip().splitlines()[-1][:160])
    return out


def main() -> int:
    print("== 1/4 مكتبات Python (torch CPU + المكتبات اللي Wav2Lip بيحتاجها)")
    run([sys.executable, "-m", "pip", "install", "--upgrade", *DEPS,
         "--extra-index-url", "https://download.pytorch.org/whl/cpu"])

    print("== 2/4 كود Wav2Lip")
    if not os.path.exists(os.path.join(DEST, "inference.py")):
        os.makedirs(os.path.dirname(DEST), exist_ok=True)
        run(["git", "clone", "--depth", "1", REPO, DEST])
    else:
        print("   موجود بالفعل")

    print("== 3/4 الأوزان")
    import requests
    for rel, url in WEIGHTS.items():
        dest = os.path.join(DEST, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.exists(dest) and os.path.getsize(dest) > 1000000:
            print(f"   {rel} موجود")
            continue
        print(f"   بننزّل {rel} ...")
        with requests.get(url, stream=True, timeout=300) as r:
            r.raise_for_status()
            total = int(r.headers.get("Content-Length", 0))
            done = 0
            with open(dest, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
                    done += len(chunk)
                    if total:
                        print(f"\r     {done * 100 // total}%", end="")
        print(f"\r   تم ({os.path.getsize(dest) // 1048576} MB)")

    print("== 4/4 ترقيع توافق النسخ الجديدة")
    _patch(DEST)
    print("\n[OK] Wav2Lip جاهز. فعّله في config.yaml:")
    print("     face:\n       mode: wav2lip\n       base_video: samples/my_face.mp4")
    print("     وشغّل: python podcast.py \"الموضوع\"")
    return 0


def _patch(dest: str) -> None:
    """librosa الجديدة بقت keyword-only لـ mel()، والكود القديم بينادي positional."""
    audio_py = os.path.join(dest, "audio.py")
    if not os.path.exists(audio_py):
        return
    src = open(audio_py, encoding="utf-8").read()
    original = src
    src = src.replace("librosa.filters.mel(hp.sample_rate, hp.n_fft, n_mels=hp.num_mels,",
                      "librosa.filters.mel(sr=hp.sample_rate, n_fft=hp.n_fft, n_mels=hp.num_mels,")
    src = src.replace("librosa.filters.mel(hp.sample_rate, hp.n_fft,",
                      "librosa.filters.mel(sr=hp.sample_rate, n_fft=hp.n_fft,")
    src = src.replace("librosa.core.stft(y=y, n_fft=hp.n_fft",
                      "librosa.stft(y=y, n_fft=hp.n_fft")
    src = src.replace("librosa.filters.mel(", "librosa.filters.mel(")  # no-op, keeps intent obvious
    src = src.replace("mel = librosa.filters.mel(hp.sample_rate, hp.n_fft, n_mels=hp.num_mels,",
                      "mel = librosa.filters.mel(sr=hp.sample_rate, n_fft=hp.n_fft, n_mels=hp.num_mels,")
    if src != original:
        open(audio_py, "w", encoding="utf-8").write(src)
        print("   audio.py اتظبط لـ librosa الجديدة")

    inf = os.path.join(dest, "inference.py")
    if os.path.exists(inf):
        s = open(inf, encoding="utf-8").read()
        if "torch.load(" in s and "map_location" not in s:
            s = s.replace("torch.load(args.checkpoint_path)",
                          "torch.load(args.checkpoint_path, map_location='cpu')")
            open(inf, "w", encoding="utf-8").write(s)
            print("   inference.py اتظبط لتحميل الأوزان على CPU")


if __name__ == "__main__":
    raise SystemExit(main())
