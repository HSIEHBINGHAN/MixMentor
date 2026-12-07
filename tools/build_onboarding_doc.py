"""把 `docs/onboarding_for_gpt/` 的說明文件（Markdown）做成「截圖放在對應段落下面」的 HTML／PDF，再把整個資料夾壓成 ZIP。
（2026-11-17，給 GPT 設計新手引導用。截圖先跑 `python tools/guide_screenshots.py`。）在專案根目錄執行：
    python tools/build_onboarding_doc.py

- Markdown 轉 HTML 用這裡的小轉換器（只支援這份文件用到的語法：標題、引言、表格、清單、程式碼區塊、粗體、行內程式碼），
  不另外裝套件。每一行提到 `screenshots/xxx.png` 的「**截圖**：」段落，下面直接放那幾張圖。
- PDF 用系統的 Microsoft Edge（headless 列印），找不到 Edge 就只做 HTML。
"""
import html
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
DOC_DIR = ROOT / "docs" / "onboarding_for_gpt"
MD = DOC_DIR / "MixMentor功能總覽_新手引導素材.md"
HTML_OUT = DOC_DIR / "MixMentor功能總覽_新手引導素材.html"
PDF_OUT = DOC_DIR / "MixMentor功能總覽_新手引導素材.pdf"
ZIP_OUT = DOC_DIR.parent / "MixMentor_新手引導素材_給GPT.zip"
SHOT_RE = re.compile(r"screenshots/([\w\-]+\.png)")

CSS = """
@page { size: A4; margin: 14mm 13mm; }
body { font-family: "Microsoft JhengHei", "PingFang TC", sans-serif; font-size: 10.5pt; line-height: 1.55; color: #1d1b26; }
h1 { font-size: 20pt; color: #5b3fd1; border-bottom: 3px solid #9B6BFF; padding-bottom: 4px; }
h2 { font-size: 15pt; color: #5b3fd1; margin-top: 22px; border-bottom: 1px solid #d9d2f5; padding-bottom: 3px; page-break-after: avoid; }
h3 { font-size: 12.5pt; color: #2f6fe0; margin-top: 16px; page-break-after: avoid; }
table { border-collapse: collapse; width: 100%; margin: 8px 0; font-size: 9.5pt; page-break-inside: auto; }
th, td { border: 1px solid #cfc8e8; padding: 4px 6px; vertical-align: top; }
th { background: #efeafd; }
tr { page-break-inside: avoid; }
code { background: #f2eff9; padding: 0 3px; border-radius: 3px; font-size: 9pt; }
pre { background: #f2eff9; padding: 8px 10px; border-radius: 6px; white-space: pre-wrap; font-size: 9.5pt; }
blockquote { margin: 6px 0; padding: 4px 12px; border-left: 4px solid #9B6BFF; background: #f7f5fe; color: #444; }
figure { margin: 8px 0 12px; page-break-inside: avoid; text-align: center; }
figure img { max-width: 100%; max-height: 125mm; border: 1px solid #cfc8e8; border-radius: 6px; }
figcaption { font-size: 8.5pt; color: #666; margin-top: 2px; }
hr { border: none; border-top: 1px solid #ddd; margin: 16px 0; }
"""


def inline(text: str) -> str:
    text = html.escape(text, quote=False)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    return re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)


def figures(line: str, used: set, any_line: bool = False) -> str:
    """「**截圖**：」那一行（清單項目的話任何一行）提到的圖，放在下面；同一張只放一次。"""
    if "截圖" not in line and not any_line:
        return ""
    out = []
    for name in SHOT_RE.findall(line):
        if name in used or not (DOC_DIR / "screenshots" / name).exists():
            continue
        used.add(name)
        out.append(f'<figure><img src="screenshots/{name}"><figcaption>{name}</figcaption></figure>')
    return "".join(out)


def convert(md_text: str) -> str:
    lines = md_text.splitlines()
    out: list[str] = []
    used: set = set()
    i = 0
    list_stack: list[tuple[str, int]] = []  # (ul/ol, 縮排)

    def close_lists(to_indent: int = -1) -> None:
        while list_stack and list_stack[-1][1] > to_indent:
            out.append(f"</li></{list_stack.pop()[0]}>")

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            close_lists()
            code = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(html.escape(lines[i]))
                i += 1
            out.append("<pre>" + "\n".join(code) + "</pre>")
            i += 1
            continue
        if not stripped:
            close_lists()
            i += 1
            continue
        if stripped == "---":
            close_lists()
            out.append("<hr>")
            i += 1
            continue
        heading = re.match(r"^(#{1,3}) (.*)$", stripped)
        if heading:
            close_lists()
            level = len(heading.group(1))
            out.append(f"<h{level}>{inline(heading.group(2))}</h{level}>")
            i += 1
            continue
        if stripped.startswith(">"):
            close_lists()
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(inline(lines[i].strip().lstrip(">").strip()))
                i += 1
            out.append("<blockquote>" + "<br>".join(quote) + "</blockquote>")
            continue
        if stripped.startswith("|"):
            close_lists()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            body = [r for r in rows if not all(re.fullmatch(r":?-{3,}:?", c) for c in r)]
            head, rest = body[0], body[1:]
            table = ["<table><tr>" + "".join(f"<th>{inline(c)}</th>" for c in head) + "</tr>"]
            table += ["<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in rest]
            out.append("".join(table) + "</table>")
            continue
        item = re.match(r"^(\s*)([-*]|\d+\.) (.*)$", line)
        if item:
            indent = len(item.group(1))
            kind = "ol" if item.group(2)[0].isdigit() else "ul"
            if list_stack and list_stack[-1][1] == indent:
                out.append("</li><li>")
            elif list_stack and list_stack[-1][1] > indent:
                close_lists(indent)
                out.append("</li><li>")
            else:
                list_stack.append((kind, indent))
                out.append(f"<{kind}><li>")
            text = item.group(3)
            i += 1
            # 項目換行接著寫的行（縮排、不是新的項目）併進同一個項目
            while (i < len(lines) and lines[i].strip() and lines[i][:1].isspace()
                   and not re.match(r"^\s*([-*]|\d+\.) ", lines[i])):
                text += lines[i].strip()
                i += 1
            out.append(inline(text) + figures(text, used, any_line=True))
            continue
        # 一般段落（連續的行併成一段；行尾的「（全形括號）」後面不加空白）
        close_lists()
        para = [stripped]
        i += 1
        while i < len(lines) and lines[i].strip() and not re.match(r"^(#|>|\||```|---|\s*([-*]|\d+\.) )", lines[i]):
            para.append(lines[i].strip())
            i += 1
        text = "".join(para)
        out.append(f"<p>{inline(text)}</p>" + figures(text, used))
    close_lists()
    return "\n".join(out)


def build() -> None:
    body = convert(MD.read_text(encoding="utf-8"))
    page = (f'<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><title>MixMentor 功能總覽</title>'
            f"<style>{CSS}</style></head><body>{body}</body></html>")
    HTML_OUT.write_text(page, encoding="utf-8")
    print("HTML：", HTML_OUT)
    edge = next((p for p in (Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                             Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")) if p.exists()), None)
    if edge is None:
        print("找不到 Microsoft Edge：只做 HTML")
    else:
        PDF_OUT.unlink(missing_ok=True)
        subprocess.run([str(edge), "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                        f"--print-to-pdf={PDF_OUT}", HTML_OUT.resolve().as_uri()],
                       check=False, timeout=180, capture_output=True)
        print("PDF：", PDF_OUT if PDF_OUT.exists() else "（失敗）")
    ZIP_OUT.unlink(missing_ok=True)
    with zipfile.ZipFile(ZIP_OUT, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(DOC_DIR.rglob("*")):
            if path.is_file():
                zf.write(path, Path(DOC_DIR.name) / path.relative_to(DOC_DIR))
    print("ZIP：", ZIP_OUT, f"（{ZIP_OUT.stat().st_size / 1e6:.1f} MB）")


if __name__ == "__main__":
    build()
