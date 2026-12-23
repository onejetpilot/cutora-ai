import json
from pathlib import Path
import re


STYLES = json.loads(Path(__file__).with_name("styles.json").read_text(encoding="utf-8"))


def stamp(seconds):
    centiseconds = max(0, round(seconds * 100))
    return f"{centiseconds // 360000}:{centiseconds // 6000 % 60:02}:{centiseconds // 100 % 60:02}.{centiseconds % 100:02}"


def color(value):
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise ValueError("Ожидается цвет #RRGGBB")
    return "&H00" + value[5:7] + value[3:5] + value[1:3]


def safe(text):
    return " ".join(text.split()).translate(str.maketrans({"\\": "＼", "{": "｛", "}": "｝"}))


def write_ass(path, words, width, height, preset, accent=None, font_size=None):
    style = STYLES[preset]
    font_size = font_size or round(min(width, height) * style["scale"])
    highlight = color(accent or style["accent"])
    primary = highlight if accent and not style["active"] else "&H00FFFFFF"
    lines = [f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Cutora,{style['font']},{font_size},{primary},&H00FFFFFF,&H650A1014,&H880A1014,{style['bold']},{style['italic']},0,0,100,100,0,0,{style['box']},{style['outline']},1,2,{round(width*.08)},{round(width*.08)},{round(height*.18)},1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text"""]
    groups = []
    group = []
    limit = max(1, int(width * .80 / (font_size * .75)))
    for word in words:
        if group and (len(group) == style["words"] or
                      sum(len(w.text.strip()) + 1 for w in group) + len(word.text.strip()) > limit or
                      word.start - group[-1].end > .35 or group[-1].text.rstrip().endswith((".", "?", "!"))):
            groups.append(group)
            group = []
        group.append(word)
    if group:
        groups.append(group)

    def event(start, end, text):
        if stamp(end) != stamp(start) and end > start:
            lines.append(f"Dialogue: 0,{stamp(start)},{stamp(end)},Cutora,,0,0,0,,{text}")

    for group in groups:
        tokens = [safe(word.text) for word in group]
        if style["upper"]:
            tokens = [token.upper() for token in tokens]
        longest = max(len(part) for token in tokens for part in (token.split() or [""]))
        fit = r"{\fs" + str(max(8, int(font_size * limit / longest))) + "}" if longest > limit else ""
        if not style["active"]:
            event(group[0].start, group[-1].end, fit + r"{\fad(65,65)}" + " ".join(tokens))
            continue
        for index, word in enumerate(group):
            end = group[index + 1].start if index + 1 < len(group) else group[-1].end
            styled = tokens.copy()
            zoom = r"\fscx112\fscy112\t(0,130,\fscx100\fscy100)" if style["active"] == "pop" else ""
            styled[index] = r"{\1c" + highlight + "&" + zoom + "}" + styled[index] + r"{\r}" + fit
            event(word.start, end, fit + " ".join(styled))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
