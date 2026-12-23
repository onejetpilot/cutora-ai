"""Build video fixtures from offline text-to-speech, then discard intermediate WAVs."""
import argparse
from pathlib import Path
import subprocess
import tempfile

from cutora.engine import run


def build(module, directory):
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        tmp = Path(temp)
        subprocess.run(["node", str(Path(__file__).with_name("speech-fixtures.cjs")),
                        str(module), str(tmp)], check=True)
        for language in ("en", "ru"):
            run("ffmpeg", ["-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                           "-i", "color=0x283c32:size=320x240:rate=30",
                           "-i", tmp / (language + "0.wav"),
                           "-f", "lavfi", "-t", "2.7", "-i", "anullsrc=r=22050:cl=mono",
                           "-i", tmp / (language + "1.wav"),
                           "-filter_complex", "[1:a][2:a][3:a]concat=n=3:v=0:a=1[a]",
                           "-map", "0:v", "-map", "[a]", "-shortest", "-c:v", "libx264", "-c:a", "aac",
                           directory / (language + ".mp4")])
        run("ffmpeg", ["-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                       "-i", "color=black:size=320x240:rate=30:d=6", "-f", "lavfi",
                       "-i", "anullsrc=r=22050:cl=mono", "-t", "6", "-c:v", "libx264",
                       "-c:a", "aac", directory / "silent.mp4"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("text2wav", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.text2wav, args.output)
