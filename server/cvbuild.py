"""Builds the CV: site content -> LaTeX source (cv/cv.tex.j2) -> PDF with pdflatex.

All text from the admin is escaped before it reaches LaTeX, so content can never inject LaTeX commands.
pdflatex runs without shell-escape and in "paranoid" file mode (no reading or writing outside its temp folder).
"""
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from jinja2 import Environment, FileSystemLoader

CV_DIR = Path(__file__).resolve().parent.parent / "cv"

_TEX_SPECIAL = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
                "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
_EXTRA_OK = set("–—‘’“”•…€™")  # punctuation pdfLaTeX's utf8 input handles with the fonts we use


class CvError(Exception):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def tex(value) -> str:
    """Escape plain text for LaTeX. **double asterisks** make text bold."""
    out = []
    for ch in str(value if value is not None else ""):
        if ch in _TEX_SPECIAL:
            out.append(_TEX_SPECIAL[ch])
        elif ch in "\n\r\t":
            out.append(" ")
        elif ord(ch) < 0x180 or ch in _EXTRA_OK:
            out.append(ch)
        # anything else (emoji, CJK, ...) is dropped: pdfLaTeX cannot typeset it with these fonts
    s = "".join(out)
    return re.sub(r"\*\*(.+?)\*\*", r"\\textbf{\1}", s)


def texurl(url: str) -> str:
    return str(url or "").replace("\\", "").replace("%", r"\%").replace("#", r"\#").replace("{", "").replace("}", "")


def pdfsafe(value) -> str:
    return re.sub(r"[^A-Za-z0-9 .,\-]", "", str(value or ""))


def _env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(CV_DIR)),
        block_start_string=r"\BLOCK{", block_end_string="}",
        variable_start_string=r"\VAR{", variable_end_string="}",
        comment_start_string=r"\#{", comment_end_string="}",
        trim_blocks=True, lstrip_blocks=True, autoescape=False, keep_trailing_newline=True)
    env.filters["tex"] = tex
    env.filters["texurl"] = texurl
    env.filters["pdfsafe"] = pdfsafe
    return env


def _href(url: str, label: str | None = None) -> str:
    u = str(url or "").strip()
    if not re.match(r"^(https?://|mailto:)", u, re.I):
        return ""
    return rf"\href{{{texurl(u)}}}{{{tex(label or re.sub(r'^(https?://|mailto:)(www\.)?', '', u).rstrip('/'))}}}"


def _lines(value) -> list[str]:
    if isinstance(value, str):
        value = value.split("\n")
    return [str(v).strip() for v in (value or []) if str(v).strip()]


def build_context(site: dict, site_url: str) -> dict:
    hero, contact, cv = site.get("hero", {}), site.get("contact", {}), site.get("cv", {}) or {}
    items = []
    if contact.get("email"):
        items.append(_href("mailto:" + contact["email"], contact["email"]))
    if cv.get("show_phone", True) and contact.get("phone"):
        items.append(tex(contact["phone"]))
    if contact.get("location"):
        items.append(tex(contact["location"]))
    for key in ("linkedin", "github"):
        if contact.get(key):
            items.append(_href(contact[key]))
    host = urlparse(site_url).hostname
    if host and host not in ("localhost", "127.0.0.1"):
        items.append(_href(site_url, host))
    return {
        "name": hero.get("name", ""),
        "headline": cv.get("headline") or hero.get("role", ""),
        "contact_line": r" \ \textbar\ \ ".join(i for i in items if i),
        "cv": cv,
        "education": site.get("education", []),
        "experience": site.get("experience", []),
        "certifications": _lines(site.get("certifications")),
        "cv_projects": cv.get("projects", []),
        "skill_groups": cv.get("skill_groups", []),
        "strengths": cv.get("strengths", []),
        "leadership": _lines(cv.get("leadership")),
        "languages_line": r"\par ".join(tex(x) for x in _lines(cv.get("languages"))),
        "interests": _lines(cv.get("interests")),
        "references": cv.get("references", ""),
    }


def render_tex(site: dict, site_url: str) -> str:
    return _env().get_template("cv.tex.j2").render(**build_context(site, site_url))


def latex_available() -> bool:
    return shutil.which("pdflatex") is not None


def compile_pdf(source: str) -> bytes:
    exe = shutil.which("pdflatex")
    if not exe:
        raise CvError("LaTeX is not installed on this server. See the README, section 'CV (LaTeX)'.", 503)
    with tempfile.TemporaryDirectory(prefix="cv-") as td:
        (Path(td) / "cv.tex").write_text(source, encoding="utf-8")
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": td, "TEXMFVAR": td, "TEXMFCONFIG": td,
               "openin_any": "p", "openout_any": "p"}
        try:
            run = subprocess.run([exe, "-interaction=nonstopmode", "-halt-on-error", "-no-shell-escape",
                                  "-output-directory", td, "cv.tex"], cwd=td, env=env,
                                 capture_output=True, timeout=90)
        except subprocess.TimeoutExpired:
            raise CvError("LaTeX took too long and was stopped.", 504)
        pdf = Path(td) / "cv.pdf"
        if run.returncode != 0 or not pdf.exists():
            log = (Path(td) / "cv.log").read_text(errors="replace") if (Path(td) / "cv.log").exists() else ""
            errs = re.findall(r"^! .*(?:\n.*){0,2}", log, re.M)
            raise CvError("LaTeX could not build the CV: " + " | ".join(e.replace("\n", " ") for e in errs[:2])[:400])
        return pdf.read_bytes()
