import argparse
import json
from pathlib import Path

from cutora.engine import EditError, FORMATS, analyze, render
from cutora.subtitles import STYLES


def main():
    parser = argparse.ArgumentParser(description="Cutora AI — локальный видеомонтаж")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--language", choices=["auto", "ru", "en"], default="auto")
    parser.add_argument("--model", default="base")
    parser.add_argument("--cut-mode", choices=["none", "light", "smart"], default="smart")
    parser.add_argument("--format", choices=["original", *FORMATS], default="original")
    parser.add_argument("--style", choices=list(STYLES), default="glass")
    parser.add_argument("--subtitles", choices=["true", "false"], default="true")
    parser.add_argument("--enhance-audio", action="store_true")
    parser.add_argument("--accent")
    parser.add_argument("--font-size", type=int, choices=range(16, 161), metavar="16–160")
    parser.add_argument("--plan-in", type=Path)
    parser.add_argument("--plan-out", type=Path)
    args = parser.parse_args()
    if args.plan_out and args.plan_out.resolve() in {args.input.resolve(), args.output.resolve()}:
        parser.error("Путь JSON должен отличаться от путей исходника и экспорта")
    try:
        language = None if args.language == "auto" else args.language
        project = (json.loads(args.plan_in.read_text(encoding="utf-8-sig")) if args.plan_in
                   else analyze(args.input, language, args.model, args.cut_mode))
        if args.plan_out:
            args.plan_out.write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
        render(args.input, args.output, project, style=args.style, ratio=args.format,
               subtitles=args.subtitles == "true", accent=args.accent, font_size=args.font_size,
               enhance_audio=args.enhance_audio)
    except (EditError, OSError, ValueError, KeyError, RuntimeError) as error:
        parser.exit(1, f"Cutora AI: {error}\n")


if __name__ == "__main__":
    main()
