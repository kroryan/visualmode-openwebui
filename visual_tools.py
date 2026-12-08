"""
title: Visual Tools
author: kroryan
author_url: https://github.com/kroryan/visualmode-openwebui
funding_url: https://github.com/kroryan/visualmode-openwebui
icon_url: https://raw.githubusercontent.com/kroryan/visualmode-openwebui/main/docs/icon.png
description: Interactive visuals rendered right inside the chat, each one enlargeable, full-screen and downloadable (PNG/SVG/CSV) -- Plotly charts (line, area, bar, stacked, scatter, donut, with phase bands and annotated pivots), Mermaid diagrams, sortable tables, KPI cards and free SVG/HTML canvases. The model only supplies the data; the tool guarantees a clean, readable, colour-blind-safe render in light or dark mode.
version: 1.3.0
license: MIT
required_open_webui_version: 0.13.0
"""

import ast
import asyncio
import html
import json
import re
from typing import Any, Awaitable, Callable, Optional

from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

# Categorical palettes (fixed order, never cycled), validated for colour-vision deficiency on their surfaces.
PALETTE = {
    "dark": ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"],
    "light": ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"],
}
MAX_SERIES = 8

DATE_RE = re.compile(r"^\d{4}(-\d{1,2}(-\d{1,2}([ T]\d{1,2}:\d{2}(:\d{2})?)?)?)?$")
QUARTER_RE = re.compile(r"^(\d{4})[-\s]?Q([1-4])$", re.I)
QUARTER_MID = {"1": "02-15", "2": "05-15", "3": "08-15", "4": "11-15"}

Emitter = Optional[Callable[[dict], Awaitable[None]]]


# ---------------------------------------------------------------- input parsing


def _load(value: Any, what: str) -> Any:
    """Accept JSON, Python literals or already-parsed values; strip code fences models like to add."""
    if value is None or isinstance(value, (list, dict, int, float)):
        return value
    text = str(value).strip()
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text).strip()
    if not text:
        return None
    for candidate in (text, _close_brackets(text)):
        for parse in (json.loads, ast.literal_eval):
            try:
                return parse(candidate)
            except Exception:
                pass
    raise ValueError(f"'{what}' is not valid JSON: {text[:120]}")


def _close_brackets(text: str) -> str:
    """Append the closing brackets/quote a model forgot at the end of a long JSON value."""
    stack, in_str, esc = [], False, False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "[{":
            stack.append("]" if ch == "[" else "}")
        elif ch in "]}" and stack:
            stack.pop()
    return text + ('"' if in_str else "") + "".join(reversed(stack))


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip().replace("−", "-").replace(",", "").replace("%", "").replace("$", "").replace("€", "")
        try:
            return float(s)
        except ValueError:
            return None
    return None


def _norm_x(v: Any) -> Any:
    if isinstance(v, str):
        s = v.strip()
        m = QUARTER_RE.match(s)
        if m:
            return f"{m.group(1)}-{QUARTER_MID[m.group(2)]}"
        return s
    return v


def _pairs(points: Any) -> tuple[list, list]:
    xs, ys = [], []
    if isinstance(points, dict):
        points = list(points.items())
    for p in points or []:
        if isinstance(p, dict):
            x = p.get("x", p.get("label", p.get("date", p.get("name"))))
            y = p.get("y", p.get("value"))
        elif isinstance(p, (list, tuple)) and len(p) >= 2:
            x, y = p[0], p[1]
        else:
            x, y = len(xs) + 1, p
        xs.append(_norm_x(x))
        ys.append(_num(y))
    return xs, ys


def _series(data: Any) -> list[dict]:
    """Normalise every shape a model tends to produce into [{name, x, y}]."""
    if isinstance(data, dict):
        if "series" in data:
            return _series(data["series"])
        if "x" in data and "y" in data:
            data = [data]
        elif all(isinstance(v, (list, dict)) for v in data.values()):
            data = [{"name": k, "points": v} for k, v in data.items()]
        else:  # {"label": value, ...} -> one series
            data = [{"name": "", "points": list(data.items())}]
    if not isinstance(data, list) or not data:
        raise ValueError("'series' is empty")
    while len(data) == 1 and isinstance(data[0], list) and data[0] and isinstance(data[0][0], (list, dict)):
        data = data[0]  # [[...]] -> [...]
    if all(isinstance(d, list) and d and all(isinstance(e, dict) for e in d) for d in data):
        data = [e for d in data for e in d]  # [[{series}], [{series}]] -> [{series}, {series}]
    if not isinstance(data[0], dict) or not ({"x", "points", "data", "values", "y"} & set(data[0])):
        data = [{"name": "", "points": data}]  # a bare list of points / {label, value} objects
    out = []
    for i, s in enumerate(data):
        name = str(s.get("name") or s.get("label") or (f"Series {i + 1}" if len(data) > 1 else ""))
        if "x" in s and "y" in s:
            xs = [_norm_x(v) for v in s["x"]]
            ys = [_num(v) for v in s["y"]]
        else:
            xs, ys = _pairs(s.get("points") or s.get("data") or s.get("values") or [])
        n = min(len(xs), len(ys))
        out.append({"name": name, "x": xs[:n], "y": ys[:n]})
    return [s for s in out if s["x"]]


def _x_kind(series: list[dict]) -> str:
    xs = [x for s in series for x in s["x"]]
    if xs and all(isinstance(x, str) and DATE_RE.match(x) for x in xs):
        return "date"
    if xs and all(_num(x) is not None and not isinstance(x, str) for x in xs):
        return "linear"
    return "category"


def _bands(raw: Any) -> list[dict]:
    out = []
    for b in raw or []:
        if isinstance(b, dict):
            start, end = b.get("start", b.get("from")), b.get("end", b.get("to"))
            label, tone = str(b.get("label", "")), b.get("tone")
        elif isinstance(b, (list, tuple)) and len(b) >= 2:
            start, end = b[0], b[1]
            label = str(b[3] if len(b) > 3 else b[2] if len(b) > 2 and not isinstance(b[2], (int, bool)) else "")
            tone = b[2] if len(b) > 3 else None
        else:
            continue
        if tone in (1, True, "1"):
            tone = "up"
        elif tone in (0, False, "0"):
            tone = "down"
        if tone not in ("up", "down", "neutral"):
            t = label.strip()
            tone = "down" if t[:1] in "-−–" else "up" if t[:1] == "+" else "neutral"
        out.append({"start": _norm_x(start), "end": _norm_x(end), "label": label, "tone": tone})
    return out


def _markers(raw: Any) -> list[dict]:
    out = []
    for m in raw or []:
        if isinstance(m, dict):
            out.append({"x": _norm_x(m.get("x", m.get("date"))), "y": _num(m.get("y", m.get("value"))), "label": str(m.get("label", m.get("text", "")))})
        elif isinstance(m, (list, tuple)) and len(m) >= 3:
            out.append({"x": _norm_x(m[0]), "y": _num(m[1]), "label": str(m[2])})
    return [m for m in out if m["y"] is not None]


def _js(value: Any) -> str:
    """JSON that is safe inside a <script> element."""
    return json.dumps(value, ensure_ascii=False).replace("</", "<\\/").replace("<!--", "<\\!--")


def _esc(text: Any) -> str:
    return html.escape(str(text or ""), quote=True)


# ---------------------------------------------------------------- page shell

SHELL_CSS = """
:root{--bg:#171717;--card:#1f1f1f;--line:#2e2e2e;--grid:#2a2a2a;--text:#efefef;--muted:#9c9c9c;--up:#0aac23;--down:#eb6263;--accent:#338ced}
:root.light{--bg:#ffffff;--card:#f7f7f7;--line:#e3e3e3;--grid:#ececec;--text:#191919;--muted:#666666;--up:#008a17;--down:#dc3c3d;--accent:#257de0}
*{box-sizing:border-box}html,body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.vt{padding:12px 14px 10px}.vt h2{font-size:16px;font-weight:600;margin:2px 0 8px}
.note{color:var(--muted);font-size:12px;margin:8px 0 0}
details{margin-top:8px}summary{cursor:pointer;color:var(--muted);font-size:12px;user-select:none}
table{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}
th,td{padding:6px 10px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}
th{position:sticky;top:0;background:var(--card);font-weight:600;cursor:pointer}th:hover{color:var(--accent)}
td.n,th.n{text-align:right}tr:hover td{background:var(--card)}
.scroll{overflow:auto;max-height:440px;border:1px solid var(--line);border-radius:8px}
.err{color:var(--down);font-size:13px;white-space:pre-wrap}
.hd{display:flex;align-items:flex-start;gap:8px;margin:2px 0 8px}.hd h2{flex:1;margin:2px 0 0}
.tb{display:flex;gap:4px;position:relative;flex:none;margin-left:auto}
.tb>button{background:transparent;border:1px solid var(--line);color:var(--muted);border-radius:7px;width:28px;height:28px;display:grid;place-items:center;cursor:pointer;padding:0}
.tb>button:hover,.tb>button.on{color:var(--text);border-color:var(--muted)}.tb svg{width:15px;height:15px}
.menu{position:absolute;right:0;top:32px;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:4px;z-index:20;min-width:150px;box-shadow:0 8px 24px rgba(0,0,0,.3)}
.menu button{display:block;width:100%;text-align:left;background:transparent;border:0;border-radius:5px;padding:7px 10px;font:13px system-ui,sans-serif;color:var(--text);cursor:pointer}
.menu button:hover{background:var(--line)}
:fullscreen{background:var(--bg);overflow:auto}:fullscreen body{min-height:100vh;display:flex;flex-direction:column;justify-content:center}:fullscreen .vt{box-sizing:border-box;width:100%;max-width:1600px;margin:0 auto;padding:16px 28px}:fullscreen #d svg,:fullscreen .cv svg{display:block;margin:0 auto}:fullscreen .kgrid{grid-template-columns:repeat(auto-fit,minmax(200px,1fr))}:fullscreen .vt h2{font-size:20px}:fullscreen table{font-size:15px}:fullscreen th,:fullscreen td{padding:9px 14px}:fullscreen .note{font-size:13px}
.vt.big .scroll{max-height:none}:fullscreen .scroll{max-height:calc(100vh - 160px)}
pre.src{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px;overflow:auto;font-size:12px;color:var(--muted)}
"""

SHELL_JS = """
(function(){
  var mode=document.documentElement.dataset.theme;
  var dark=mode==='dark'||(mode!=='light'&&!(window.matchMedia&&matchMedia('(prefers-color-scheme: light)').matches));
  if(!dark)document.documentElement.classList.add('light');
  window.VT_DARK=dark;
  function post(){try{parent.postMessage({type:'iframe:height',height:Math.ceil(document.documentElement.getBoundingClientRect().height)},'*')}catch(e){}}
  window.VT_POST=post;
  addEventListener('load',post);
  if(window.ResizeObserver)new ResizeObserver(post).observe(document.documentElement);
  document.addEventListener('toggle',post,true);
})();
window.VT_NAME=function(ext){return ((document.title||'visual').normalize('NFD').replace(/[\\u0300-\\u036f]/g,'').replace(/[^\\w]+/g,'-').replace(/^-+|-+$/g,'').slice(0,60)||'visual')+'.'+ext};
window.VT_SAVE=function(blob,ext){var a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=VT_NAME(ext);document.body.appendChild(a);a.click();setTimeout(function(){URL.revokeObjectURL(a.href);a.remove()},2000)};
window.VT_CSV=function(cols,rows){var q=function(v){v=v==null?'':String(v);return /[",;\\n]/.test(v)?'"'+v.replace(/"/g,'""')+'"':v};
  VT_SAVE(new Blob(['\\ufeff'+[cols].concat(rows).map(function(r){return r.map(q).join(',')}).join('\\n')],{type:'text/csv;charset=utf-8'}),'csv')};
window.VT_SVGTEXT=function(svg){var c=svg.cloneNode(true),r=svg.getBoundingClientRect(),cs=getComputedStyle(document.documentElement);
  c.setAttribute('xmlns','http://www.w3.org/2000/svg');if(!c.getAttribute('width'))c.setAttribute('width',Math.round(r.width));c.setAttribute('height',Math.round(r.height));c.style.maxWidth='none';
  var t=new XMLSerializer().serializeToString(c);return t.replace(/var\\(--([a-z]+)\\)/g,function(_,n){return cs.getPropertyValue('--'+n).trim()||'currentColor'})};
window.VT_SVG=function(svg){VT_SAVE(new Blob([VT_SVGTEXT(svg)],{type:'image/svg+xml'}),'svg')};
window.VT_PNG=function(svg){var r=svg.getBoundingClientRect(),k=Math.max(2,1600/Math.max(1,r.width)),u=URL.createObjectURL(new Blob([VT_SVGTEXT(svg)],{type:'image/svg+xml'})),im=new Image();
  im.onload=function(){var cv=document.createElement('canvas');cv.width=Math.round(r.width*k);cv.height=Math.round(r.height*k);var g=cv.getContext('2d');
    g.fillStyle=getComputedStyle(document.body).backgroundColor||'#fff';g.fillRect(0,0,cv.width,cv.height);g.drawImage(im,0,0,cv.width,cv.height);URL.revokeObjectURL(u);cv.toBlob(function(b){VT_SAVE(b,'png')})};im.src=u};
window.VT_HTML=function(){var d=document.documentElement.cloneNode(true);d.querySelectorAll('.tb').forEach(function(n){n.remove()});VT_SAVE(new Blob(['<!DOCTYPE html>'+d.outerHTML],{type:'text/html'}),'html')};
var VT_IC={big:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/></svg>',
  small:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 14h6v6M20 10h-6V4M14 10l7-7M3 21l7-7"/></svg>',
  fs:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M8 3H5a2 2 0 0 0-2 2v3M16 3h3a2 2 0 0 1 2 2v3M8 21H5a2 2 0 0 1-2-2v-3M16 21h3a2 2 0 0 0 2-2v-3"/></svg>',
  dl:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v11M7 10l5 5 5-5M5 20h14"/></svg>'};
window.VT_TOOLBAR=function(o){var tb=document.querySelector('.tb');if(!tb)return;var st={big:false,fs:false};
  var btn=function(ic,title,fn){var b=document.createElement('button');b.type='button';b.innerHTML=ic;b.title=title;b.setAttribute('aria-label',title);b.onclick=fn;tb.appendChild(b);return b};
  var lay=function(){document.querySelector('.vt').classList.toggle('big',st.big);if(o.layout)o.layout(st);setTimeout(VT_POST,60)};
  var bb=null,setBig=function(v){st.big=v;if(bb){bb.innerHTML=v?VT_IC.small:VT_IC.big;bb.title=v?'Shrink':'Enlarge';bb.classList.toggle('on',v)}};
  if(o.layout!==false){bb=btn(VT_IC.big,'Enlarge',function(){setBig(!st.big);lay()})}
  if(document.fullscreenEnabled)btn(VT_IC.fs,'Full screen',function(){document.fullscreenElement?document.exitFullscreen():document.documentElement.requestFullscreen().catch(function(){})});
  document.addEventListener('fullscreenchange',function(){var on=!!document.fullscreenElement;
    if(on&&!st.fs){st.prev=st.big;setBig(true)}else if(!on&&st.fs){setBig(!!st.prev)}st.fs=on;lay()});
  if(o.downloads&&o.downloads.length){var menu=null;btn(VT_IC.dl,'Download',function(e){e.stopPropagation();if(menu){menu.remove();menu=null;return}
    menu=document.createElement('div');menu.className='menu';o.downloads.forEach(function(d){var b=document.createElement('button');b.type='button';b.textContent=d[0];
      b.onclick=function(){menu.remove();menu=null;try{d[1]()}catch(err){console.error(err)}};menu.appendChild(b)});tb.appendChild(menu);VT_POST()});
    document.addEventListener('click',function(){if(menu){menu.remove();menu=null}})}
};
window.VT_TABLE=function(el,cols,rows){
  var t=document.createElement('table'),h=t.createTHead().insertRow(),b=t.createTBody(),dir={};
  var num=cols.map(function(_,i){return rows.length>0&&rows.every(function(r){var v=r[i];return v===null||v===''||typeof v==='number'||!isNaN(parseFloat(String(v).replace(/[,%$\\u20ac\\u2212]/g,'')))})});
  function fill(rs){b.innerHTML='';rs.forEach(function(r){var tr=b.insertRow();cols.forEach(function(_,i){var td=tr.insertCell(),v=r[i];td.textContent=(v===null||v===undefined)?'':(typeof v==='number'?v.toLocaleString(undefined,{maximumFractionDigits:4}):String(v));if(num[i])td.className='n'})})}
  cols.forEach(function(c,i){var th=document.createElement('th');th.textContent=c;if(num[i])th.className='n';th.title='Sort';th.onclick=function(){dir[i]=!dir[i];var k=function(v){if(num[i]){var f=parseFloat(String(v).replace(/[,%$\\u20ac]/g,'').replace('\\u2212','-'));return isNaN(f)?-Infinity:f}return String(v==null?'':v).toLowerCase()};fill(rows.slice().sort(function(a,z){var x=k(a[i]),y=k(z[i]);return (x>y?1:x<y?-1:0)*(dir[i]?1:-1)}))};h.appendChild(th)});
  fill(rows);var w=document.createElement('div');w.className='scroll';w.appendChild(t);el.appendChild(w);
};
"""


def _page(title: str, body: str, theme: Any, head: str = "", note: str = "") -> str:
    theme, bg = theme if isinstance(theme, tuple) else (theme, "")
    theme = theme if theme in ("dark", "light", "auto") else "auto"
    if bg:  # match Open WebUI's own chat background exactly
        head = f"<style>:root,:root.light{{--bg:{bg}}}</style>" + head
    title_html = f'<div class="hd"><h2>{_esc(title)}</h2><div class="tb"></div></div>'
    note_html = f'<p class="note">{_esc(note)}</p>' if note else ""
    return (
        f'<!DOCTYPE html><html data-theme="{theme}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{_esc(title)}</title><style>{SHELL_CSS}</style><script>{SHELL_JS}</script>{head}</head>"
        f'<body><div class="vt">{title_html}{body}{note_html}</div></body></html>'
    )


def _embed(page: str, context: str):
    return HTMLResponse(content=page, headers={"Content-Disposition": "inline"}), context


AFTER = (
    " It is already visible to the user right above your reply: do not repeat its data, code or a text version of it. "
    "Now explain what it shows, in the same language the user writes in."
)


class Tools:
    class Valves(BaseModel):
        theme: str = Field(default="auto", description="auto = follow the theme Open WebUI is showing (falls back to the device setting); dark or light to force one")
        chart_height: int = Field(default=420, description="Chart height in pixels (width is always responsive)")
        show_data_table: bool = Field(default=True, description="Add a collapsible, sortable data table under every chart")
        max_points: int = Field(default=5000, description="Maximum points per series (extra points are evenly thinned)")
        plotly_url: str = Field(default="https://cdn.jsdelivr.net/npm/plotly.js-dist-min@2.35.2/plotly.min.js", description="Plotly bundle URL")
        mermaid_url: str = Field(default="https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs", description="Mermaid ESM bundle URL")

    class UserValves(BaseModel):
        theme: str = Field(default="default", description="default (follow Open WebUI), dark, light or auto (device)")

    def __init__(self):
        self.valves = self.Valves()

    async def _theme(self, event_call, user: Optional[dict] = None) -> tuple[str, str]:
        """Use the theme Open WebUI is showing right now (read from the page), else the valve."""
        choice = (self.valves.theme or "auto").lower()
        uv = (user or {}).get("valves")
        if uv is not None and getattr(uv, "theme", "default") in ("dark", "light", "auto"):
            choice = uv.theme
        if choice in ("dark", "light") or not event_call:
            return choice, ""
        code = (
            "const d=document.documentElement.classList.contains('dark');"
            "const pick=(el)=>{const c=el&&getComputedStyle(el).backgroundColor;return c&&!/rgba\\(0, 0, 0, 0\\)|transparent/.test(c)?c:''};"
            "const m=document.querySelector('#messages-container')||document.querySelector('main');"
            "return JSON.stringify({dark:d,bg:pick(m)||pick(document.body)||pick(document.documentElement)});"
        )
        try:
            res = await asyncio.wait_for(event_call({"type": "execute", "data": {"code": code}}), timeout=3)
            info = json.loads(res) if isinstance(res, str) else (res or {})
            bg = str(info.get("bg") or "")
            if not re.fullmatch(r"rgba?\([\d.,\s]+\)|#[0-9a-fA-F]{3,8}", bg):
                bg = ""
            return ("dark" if info.get("dark") else "light"), bg
        except Exception:
            return choice, ""

    async def _status(self, emitter: Emitter, text: str, done: bool = False) -> None:
        if emitter:
            try:
                await emitter({"type": "status", "data": {"description": text, "done": done}})
            except Exception:
                pass

    # ------------------------------------------------------------ chart

    async def chart(
        self,
        title: str,
        series: str,
        kind: str = "line",
        y_label: str = "",
        x_label: str = "",
        y_scale: str = "auto",
        bands: str = "",
        markers: str = "",
        note: str = "",
        __event_emitter__: Emitter = None,
        __event_call__: Optional[Callable] = None,
        __user__: Optional[dict] = None,
    ):
        """
        Draw an interactive chart in the chat. Use it for ANY numeric data: prices or values over time, cycles, comparisons, rankings, shares, distributions. You only pass data; styling is automatic.
        :param title: Short chart title with the unit, in the user's language, e.g. "Gold 1971-2026 (USD/oz)".
        :param series: JSON with the data. One series: [["2020-01-01", 1520], ["2021-01-01", 1890]]. Several: [{"name": "Gold", "points": [["2020-01-01", 1520], ...]}, {"name": "Silver", "points": [...]}]. Categories: [["Spain", 48], ["France", 68]]. Dates must be ISO (YYYY, YYYY-MM or YYYY-MM-DD); values must be plain numbers. Max 8 series.
        :param kind: One of line, area, bar, hbar (horizontal bars, best for rankings/long labels), stacked (stacked bars), scatter, donut (shares of a whole, max ~8 slices).
        :param y_label: Y axis title with unit, e.g. "USD/oz" or "%".
        :param x_label: X axis title (optional; leave empty for dates).
        :param y_scale: auto (log when values span more than 30x), linear or log.
        :param bands: Optional JSON list of shaded periods drawn behind a time chart, e.g. cycles or phases: [["1971-08-15", "1980-01-21", "+2330%"], ["1980-01-21", "1999-07-20", "-70%"]]. Labels starting with + are green, with - red.
        :param markers: Optional JSON list of labelled key points (exact peaks, lows, events, with their real values from your sources), 3-8 items; on a single line they are added to the line so it passes through them: [["1980-01-21", 850, "Peak 1980"], ["1999-07-20", 253, "Low 1999"]].
        :param note: Optional source or caveat shown under the chart, e.g. "Approximate yearly closes".
        :return: The chart, embedded in the chat.
        """
        await self._status(__event_emitter__, "Drawing chart…")
        try:
            data = _series(_load(series, "series"))
            band_list = _bands(_load(bands, "bands")) if bands else []
            marker_list = _markers(_load(markers, "markers")) if markers else []
        except Exception as e:
            await self._status(__event_emitter__, "Chart data could not be read", True)
            return f"Error: {e}. Call chart again with valid JSON as shown in the parameter descriptions."

        kind = (kind or "line").lower().strip()
        kind = {"pie": "donut", "doughnut": "donut", "column": "bar", "columns": "bar", "barh": "hbar", "horizontal": "hbar",
                "stacked_bar": "stacked", "stack": "stacked", "points": "scatter", "lines": "line"}.get(kind, kind)
        if kind not in ("line", "area", "bar", "hbar", "stacked", "scatter", "donut"):
            kind = "line"
        dropped = max(0, len(data) - MAX_SERIES)
        data = data[:MAX_SERIES]
        cap = max(50, int(self.valves.max_points))
        for s in data:
            if len(s["x"]) > cap:
                step = len(s["x"]) / cap
                idx = sorted({int(i * step) for i in range(cap)} | {len(s["x"]) - 1})
                s["x"], s["y"] = [s["x"][i] for i in idx], [s["y"][i] for i in idx]

        if marker_list and len(data) == 1 and kind in ("line", "area"):
            # The line must pass through the highs/lows it labels: add marker points missing from the series.
            have = set(map(str, data[0]["x"]))
            for m in marker_list:
                if str(m["x"]) not in have:
                    data[0]["x"].append(m["x"])
                    data[0]["y"].append(m["y"])
        x_kind = _x_kind(data)
        if x_kind in ("date", "linear") and kind in ("line", "area", "scatter"):
            for s in data:
                pairs = sorted(zip(s["x"], s["y"]), key=lambda p: str(p[0]) if x_kind == "date" else float(p[0]))
                s["x"], s["y"] = [p[0] for p in pairs], [p[1] for p in pairs]
        ys = [y for s in data for y in s["y"] if y is not None]
        if not ys:
            return "Error: the series contain no numeric values. Pass plain numbers like 1520, not text."
        log = y_scale == "log" or (
            y_scale == "auto" and kind in ("line", "area", "scatter") and min(ys) > 0 and max(ys) / min(ys) >= 30
        )
        if log and min(ys) <= 0:
            log = False

        spec = {
            "kind": kind, "xKind": x_kind, "log": log, "series": data, "bands": band_list, "markers": marker_list,
            "yLabel": y_label, "xLabel": x_label, "height": max(220, int(self.valves.chart_height)), "palette": PALETTE,
            "table": bool(self.valves.show_data_table),
        }
        body = f'<div id="c" style="width:100%;height:{spec["height"]}px"></div><div id="t"></div><script>var S={_js(spec)};{CHART_JS}</script>'
        head = f'<script src="{_esc(self.valves.plotly_url)}"></script>'
        await self._status(__event_emitter__, "Chart ready", True)
        points = sum(len(s["x"]) for s in data)
        ctx = (
            f"Chart '{title}' ({kind}, {len(data)} series, {points} points"
            f"{', log scale' if log else ''}{', ' + str(len(band_list)) + ' shaded periods' if band_list else ''}) was rendered."
            f"{f' {dropped} extra series were dropped (max {MAX_SERIES}).' if dropped else ''}" + AFTER
        )
        return _embed(_page(title, body, await self._theme(__event_call__, __user__), head, note), ctx)

    # ------------------------------------------------------------ diagram

    async def diagram(self, mermaid: str, title: str = "", note: str = "", __event_emitter__: Emitter = None, __event_call__: Optional[Callable] = None, __user__: Optional[dict] = None):
        """
        Draw a diagram in the chat with Mermaid: processes, flows, architectures, hierarchies, decision trees, timelines, project plans (gantt), mind maps, sequences, state machines, entity relations.
        :param mermaid: Mermaid source only (no ``` fences). Start with flowchart TD, sequenceDiagram, timeline, gantt, mindmap, erDiagram, stateDiagram-v2, classDiagram, pie or quadrantChart. Keep it to ~15 nodes; put labels with spaces, accents or symbols in double quotes: A["Text (like this)"]; no HTML or emojis inside labels.
        :param title: Optional short title in the user's language.
        :param note: Optional caption under the diagram.
        :return: The diagram, embedded in the chat.
        """
        await self._status(__event_emitter__, "Drawing diagram…")
        src = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", str(mermaid or "").strip()).strip()
        if not src:
            return "Error: 'mermaid' is empty. Pass the Mermaid source, e.g. 'flowchart TD\\n A[\"Start\"] --> B[\"End\"]'."
        body = (
            '<div id="d" style="overflow:auto;text-align:center"></div><div id="e"></div>'
            f'<script type="module">import mermaid from {_js(self.valves.mermaid_url)};var SRC={_js(src)};{DIAGRAM_JS}</script>'
        )
        await self._status(__event_emitter__, "Diagram ready", True)
        first = src.splitlines()[0].strip()
        ctx = f"Diagram '{title or first}' ({first}) was rendered. If the user reports a syntax error, call diagram again with corrected Mermaid." + AFTER
        return _embed(_page(title, body, await self._theme(__event_call__, __user__), "", note), ctx)

    # ------------------------------------------------------------ table

    async def table(self, title: str, columns: str, rows: str, note: str = "", __event_emitter__: Emitter = None, __event_call__: Optional[Callable] = None, __user__: Optional[dict] = None):
        """
        Show a clean, sortable table in the chat (click a header to sort). Use it for specs, comparisons of options, schedules or any data with several attributes per item.
        :param title: Short title in the user's language.
        :param columns: JSON list of column names, e.g. ["Model", "Price (EUR)", "Battery (h)"].
        :param rows: JSON list of rows, each a list in column order, e.g. [["A1", 499, 12], ["B2", 649, 15]]. Use plain numbers for numeric cells.
        :param note: Optional source or caveat.
        :return: The table, embedded in the chat.
        """
        try:
            cols = [str(c) for c in (_load(columns, "columns") or [])]
            raw_rows = _load(rows, "rows") or []
        except Exception as e:
            return f"Error: {e}. Pass columns and rows as JSON lists."
        if raw_rows and isinstance(raw_rows[0], dict):
            cols = cols or list(raw_rows[0].keys())
            raw_rows = [[r.get(c) for c in cols] for r in raw_rows]
        if not cols:
            return "Error: 'columns' is empty."
        body_rows = [list(r)[: len(cols)] + [None] * (len(cols) - len(r)) for r in raw_rows if isinstance(r, (list, tuple))]
        body = f'<div id="t"></div><script>var TC={_js(cols)},TR={_js(body_rows)};VT_TABLE(document.getElementById("t"),TC,TR);VT_TOOLBAR({{downloads:[["CSV data",function(){{VT_CSV(TC,TR)}}],["HTML page",VT_HTML]]}})</script>'
        await self._status(__event_emitter__, "Table ready", True)
        ctx = f"Table '{title}' ({len(body_rows)} rows x {len(cols)} columns, sortable) was rendered." + AFTER
        return _embed(_page(title, body, await self._theme(__event_call__, __user__), "", note), ctx)

    # ------------------------------------------------------------ stats

    async def stats(self, title: str, items: str, note: str = "", __event_emitter__: Emitter = None, __event_call__: Optional[Callable] = None, __user__: Optional[dict] = None):
        """
        Show headline numbers as KPI cards (big value, label, optional change). Use it when the answer is a few key figures rather than a trend.
        :param title: Short title in the user's language.
        :param items: JSON list of cards, 1-8 items: [{"label": "Price", "value": "3,783 $", "change": "-32%", "hint": "since Jan high"}]. "change" is optional; a leading + shows green, - shows red. Set "good": false when an increase is bad (e.g. costs).
        :param note: Optional source or caveat.
        :return: The cards, embedded in the chat.
        """
        try:
            data = _load(items, "items")
        except Exception as e:
            return f"Error: {e}. Pass items as a JSON list of {{label, value, change, hint}}."
        if isinstance(data, dict):
            data = [{"label": k, "value": v} for k, v in data.items()]
        cards = []
        for it in (data or [])[:8]:
            if isinstance(it, (list, tuple)) and len(it) >= 2:
                it = {"label": it[0], "value": it[1], "change": it[2] if len(it) > 2 else ""}
            if not isinstance(it, dict):
                continue
            change = str(it.get("change") or it.get("delta") or "").strip()
            sign = 1 if change.startswith("+") else -1 if change[:1] in "-−" else 0
            good = sign * (1 if it.get("good", True) is not False else -1)
            arrow = "▲ " if sign > 0 else "▼ " if sign < 0 else ""
            tone = "var(--up)" if good > 0 else "var(--down)" if good < 0 else "var(--muted)"
            cards.append(
                '<div class="kpi">'
                f'<div class="kl">{_esc(it.get("label"))}</div><div class="kv">{_esc(it.get("value"))}</div>'
                + (f'<div class="kc" style="color:{tone}">{arrow}{_esc(change.lstrip("+"))}</div>' if change else "")
                + (f'<div class="kh">{_esc(it.get("hint"))}</div>' if it.get("hint") else "")
                + "</div>"
            )
        if not cards:
            return "Error: 'items' has no cards."
        css = (
            "<style>.kgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}"
            ".kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}"
            ".kl{color:var(--muted);font-size:12px}.kv{font-size:24px;font-weight:650;margin:2px 0;font-variant-numeric:tabular-nums}"
            ".kc{font-size:13px;font-weight:600}.kh{color:var(--muted);font-size:12px;margin-top:2px}"
            ":fullscreen .kpi{padding:18px 22px}:fullscreen .kl{font-size:14px}:fullscreen .kv{font-size:36px}:fullscreen .kc{font-size:16px}:fullscreen .kh{font-size:14px}</style>"
        )
        await self._status(__event_emitter__, "Cards ready", True)
        ctx = f"{len(cards)} KPI cards '{title}' were rendered." + AFTER
        return _embed(_page(title, f'<div class="kgrid">{"".join(cards)}</div><script>VT_TOOLBAR({{layout:false,downloads:[["HTML page",VT_HTML]]}})</script>', await self._theme(__event_call__, __user__), css, note), ctx)

    # ------------------------------------------------------------ canvas

    async def canvas(self, title: str, content: str, note: str = "", __event_emitter__: Emitter = None, __event_call__: Optional[Callable] = None, __user__: Optional[dict] = None):
        """
        Render free-form SVG or HTML (with optional <script>) in the chat: floor plans, layouts, maps, UI mockups, geometry, physics or maths simulations, small interactive demos. Use chart/diagram/table instead when they fit.
        :param title: Short title in the user's language.
        :param content: An <svg viewBox="..."> element (it is scaled to full width) or an HTML fragment with inline CSS/JS. CSS variables available: var(--text), var(--muted), var(--card), var(--line), var(--accent), var(--up), var(--down). All text inside must be in the user's language.
        :param note: Optional legend or caption.
        :return: The canvas, embedded in the chat.
        """
        src = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", str(content or "").strip()).strip()
        if not src:
            return "Error: 'content' is empty."
        if re.search(r"<html[\s>]", src, re.I):  # a full document: keep it, add the auto-height reporter
            inject = f"<script>{SHELL_JS}</script>"
            page = re.sub(r"</head>", inject + "</head>", src, count=1, flags=re.I) if re.search(r"</head>", src, re.I) else inject + src
        else:
            css = "<style>.cv svg{width:100%;height:auto;display:block}.cv svg text{fill:var(--text)}</style>"
            page = _page(title, f'<div class="cv">{src}</div><script>{CANVAS_JS}</script>', await self._theme(__event_call__, __user__), css, note)
        await self._status(__event_emitter__, "Canvas ready", True)
        return _embed(page, f"Canvas '{title}' was rendered." + AFTER)


# ---------------------------------------------------------------- front-end renderers

CHART_JS = r"""
(function(){
var D=window.VT_DARK,P=S.palette[D?'dark':'light'],cs=getComputedStyle(document.documentElement);
var C=function(n){return cs.getPropertyValue(n).trim()};
var txt=C('--text'),mut=C('--muted'),grid=C('--grid'),bg=C('--bg');
var K=S.kind,multi=S.series.length>1,horiz=K==='hbar';
var fmt=function(v){return v==null?'':Math.abs(v)>=1000?v.toLocaleString(undefined,{maximumFractionDigits:0}):v.toLocaleString(undefined,{maximumFractionDigits:2})};
var xh=S.xKind==='date'?'%{x|%d %b %Y}':'%{x}';
var traces=[];
if(K==='donut'){
  var s=S.series[0],pairs=s.x.map(function(x,i){return [x,s.y[i]]}).sort(function(a,b){return b[1]-a[1]});
  if(pairs.length>8){var rest=pairs.slice(7).reduce(function(a,p){return a+(p[1]||0)},0);pairs=pairs.slice(0,7).concat([['Other',rest]])}
  traces.push({type:'pie',hole:.56,labels:pairs.map(function(p){return p[0]}),values:pairs.map(function(p){return p[1]}),sort:false,direction:'clockwise',
    marker:{colors:P,line:{color:bg,width:2}},textinfo:'percent',textposition:'outside',outsidetextfont:{color:txt,size:12},
    hovertemplate:'%{label}: %{value:,} (%{percent})<extra></extra>'});
}else{
  S.series.forEach(function(s,i){
    var c=P[i%P.length],t={name:s.name||'',x:horiz?s.y:s.x,y:horiz?s.x:s.y,
      hovertemplate:(multi?'<b>'+(s.name||'').replace(/</g,'&lt;')+'</b> ':'')+(horiz?'%{y}: %{x:,}':((K==='line'||K==='area')&&multi?'':(S.xKind==='date'?xh:'%{x}')+': ')+'%{y:,}')+'<extra></extra>'};
    if(K==='line'||K==='area'){t.type='scatter';t.mode=s.x.length<=40?'lines+markers':'lines';t.line={color:c,width:2.2,shape:'linear'};t.marker={size:6,color:c,line:{color:bg,width:1.5}};t.connectgaps=true;
      if(K==='area'){t.fill=multi?'tonexty':'tozeroy';t.fillcolor=c+(multi?'40':'33');if(multi)t.stackgroup='a'}}
    else if(K==='scatter'){t.type='scatter';t.mode='markers';t.marker={size:9,color:c,opacity:.85,line:{color:bg,width:1.5}}}
    else{t.type='bar';t.orientation=horiz?'h':'v';t.marker={color:c,line:{color:bg,width:1},cornerradius:4};
      var mixed=!multi&&s.y.some(function(v){return v<0})&&s.y.some(function(v){return v>0});
      if(mixed)t.marker.color=s.y.map(function(v){return v<0?C('--down'):C('--up')});
      if(!multi&&s.x.length<=30){var pct=/%/.test((S.yLabel||'')+' '+(S.xLabel||''));t.text=s.y.map(function(v){return v==null?'':(v>0&&mixed?'+':'')+fmt(v)+(pct?'%':'')});
        t.textposition='outside';t.cliponaxis=false;t.textfont={color:txt,size:11};
        var lo=Math.min(0,Math.min.apply(null,s.y.filter(function(v){return v!=null}))),hi=Math.max(0,Math.max.apply(null,s.y.filter(function(v){return v!=null}))),pd=(hi-lo)*0.16||1;
        S.valRange=[lo<0?lo-pd:0,hi>0?hi+pd:0]}}
    traces.push(t);
  });
}
var ax=function(extra){return Object.assign({gridcolor:grid,zerolinecolor:grid,linecolor:grid,tickfont:{color:mut,size:11},title:{font:{color:mut,size:12}},automargin:true},extra||{})};
var L={paper_bgcolor:bg,plot_bgcolor:bg,font:{color:txt,family:'system-ui,-apple-system,Segoe UI,Roboto,sans-serif',size:12},
  margin:{l:8,r:12,t:multi&&K!=='donut'&&!S.bands.length?36:(S.bands.length?24:10),b:8},showlegend:multi||K==='donut',
  legend:{orientation:'h',x:0,y:1.02,yanchor:'bottom',traceorder:'normal',font:{color:txt,size:12},bgcolor:'rgba(0,0,0,0)'},
  hoverlabel:{bgcolor:D?'#262626':'#ffffff',bordercolor:grid,font:{color:txt}},hovermode:(K==='line'||K==='area')&&multi?'x unified':'closest',
  bargap:.28,bargroupgap:.08,barmode:K==='stacked'?'stack':'group'};
if(multi&&S.bands.length&&K!=='donut'){L.legend.y=-0.12;L.legend.yanchor='top';L.margin.t=24}
if(K==='donut'){L.legend={orientation:'h',y:-0.08,font:{color:txt}};L.margin={l:10,r:10,t:30,b:10}}
else if(horiz){L.xaxis=ax({title:{text:S.yLabel||S.xLabel},range:S.valRange,zerolinecolor:mut});L.yaxis=ax({autorange:'reversed',type:'category',gridcolor:'rgba(0,0,0,0)'})}
else{
  L.xaxis=ax({type:S.xKind==='date'?'date':S.xKind==='linear'?'linear':'category',title:{text:S.xLabel},showgrid:false});
  L.yaxis=ax({title:{text:S.yLabel},type:S.log?'log':'linear',tickformat:S.log?',.0f':undefined,dtick:S.log?'D2':undefined,rangemode:S.log?undefined:(K==='bar'||K==='stacked'||K==='area'?'tozero':'normal'),range:K==='bar'?S.valRange:undefined,zerolinecolor:K==='bar'?mut:grid});
  var up=C('--up'),down=C('--down');
  var rgba=function(h,a){h=h.replace('#','');return 'rgba('+parseInt(h.substr(0,2),16)+','+parseInt(h.substr(2,2),16)+','+parseInt(h.substr(4,2),16)+','+a+')'};
  var mid=function(a,b){if(S.xKind!=='date')return (Number(a)+Number(b))/2;return new Date((Date.parse(a)+Date.parse(b))/2).toISOString().slice(0,10)};
  L.shapes=S.bands.map(function(b){return {type:'rect',xref:'x',yref:'paper',x0:b.start,x1:b.end,y0:0,y1:1,line:{width:0},layer:'below',
    fillcolor:b.tone==='up'?rgba(up,D?.13:.10):b.tone==='down'?rgba(down,D?.13:.10):rgba(mut,.10)}});
  if(S.markers.length&&!multi){var vs=S.series[0].y.concat(S.markers.map(function(m){return m.y})).filter(function(v){return v!=null&&(!S.log||v>0)});
    var f=S.log?function(v){return Math.log10(v)}:function(v){return v},lo=Math.min.apply(null,vs.map(f)),hi=Math.max.apply(null,vs.map(f)),sp=(hi-lo)||1;
    L.yaxis.range=[lo-sp*0.06,hi+sp*0.24];if(!S.log&&lo>=0&&K==='area')L.yaxis.range[0]=0;L.yaxis.autorange=false}
  if(S.markers.length){traces.push({type:'scatter',mode:'markers',x:S.markers.map(function(m){return m.x}),y:S.markers.map(function(m){return m.y}),
    text:S.markers.map(function(m){return m.label}),showlegend:false,hovertemplate:'%{text}: %{y:,}<extra></extra>',marker:{size:9,color:txt,line:{color:bg,width:2}}})}
}
var gd=document.getElementById('c');
/* Collision-free labels: measure every label in pixels after Plotly has laid out the axes, then
   (1) stack phase labels in rows above the plot so none overlap, and
   (2) give every marker label the free spot (above/below, nudged sideways) that hits nothing. */
var mctx=document.createElement('canvas').getContext('2d');
var tw=function(t,b){mctx.font=(b?'700 ':'400 ')+'11px system-ui,-apple-system,Segoe UI,Roboto,sans-serif';return mctx.measureText(String(t)).width};
var esc=function(t){return String(t).replace(/&/g,'&amp;').replace(/</g,'&lt;')};
var busy=false,again=false;
function arrange(){
  if(K==='donut'||horiz||K==='stacked'||(!S.bands.length&&!S.markers.length))return Promise.resolve();
  if(busy){again=true;return Promise.resolve()}busy=true;
  var up=C('--up'),down=C('--down'),fl=gd._fullLayout,xa=fl.xaxis,X0=xa._offset,X1=xa._offset+xa._length;
  var px=function(x){return xa.l2p(xa.d2l(x))+X0};
  var rows=[],band=[];
  S.bands.forEach(function(b){if(!b.label)return;var a=Math.max(px(b.start),X0),z=Math.min(px(b.end),X1);if(!(z>a))return;
    var w=tw(b.label,true)+10,c=Math.min(Math.max((a+z)/2,X0+w/2),X1-w/2),l=c-w/2,r=c+w/2,row=0;
    while(rows[row]&&rows[row].some(function(iv){return l<iv[1]&&r>iv[0]}))row++;
    (rows[row]=rows[row]||[]).push([l,r]);
    band.push({xref:'paper',yref:'paper',x:(c-X0)/(X1-X0),y:1,xanchor:'center',yanchor:'bottom',yshift:2+row*15,showarrow:false,
      text:'<b>'+esc(b.label)+'</b>',font:{size:11,color:b.tone==='up'?up:b.tone==='down'?down:mut}})});
  var mt=multi&&!S.bands.length?36:Math.max(10,rows.length*15+8);
  return Plotly.relayout(gd,{'margin.t':mt,annotations:band}).then(function(){
    fl=gd._fullLayout;xa=fl.xaxis;var ya=fl.yaxis,Y0=ya._offset,Y1=ya._offset+ya._length;X0=xa._offset;X1=xa._offset+xa._length;
    var py=function(y){return ya.l2p(ya.d2l(y))+Y0};
    var pts=[];S.series.forEach(function(s){var prev=null;s.x.forEach(function(x,i){if(s.y[i]==null)return;var q=[px(x),py(s.y[i])];
      if(prev)for(var k=1;k<8;k++)pts.push([prev[0]+(q[0]-prev[0])*k/8,prev[1]+(q[1]-prev[1])*k/8]);pts.push(q);prev=q})});
    var dots=S.markers.map(function(m){return [px(m.x),py(m.y)]});
    var boxes=[],out=[];
    var segs=[],cross=function(a,b,bx){var n=12;for(var k=1;k<n;k++){var x=a[0]+(b[0]-a[0])*k/n,y=a[1]+(b[1]-a[1])*k/n;if(x>bx[0]&&x<bx[2]&&y>bx[1]&&y<bx[3])return true}return false};
    S.markers.forEach(function(m,i){var X=dots[i][0],Y=dots[i][1];if(!(X>=X0-1&&X<=X1+1))return;
      var lab=String(m.label),lines=[lab];
      if(tw(lab)+10>Math.max(120,(X1-X0)*0.3)){var cut=lab.lastIndexOf(' (');if(cut<4){var h=Math.floor(lab.length/2);cut=lab.lastIndexOf(' ',h);if(cut<4)cut=lab.indexOf(' ',h)}
        if(cut>3)lines=[lab.slice(0,cut).trim(),lab.slice(cut).trim()]}
      var w=Math.max.apply(null,lines.map(function(t){return tw(t)}))+10,H=lines.length*15+4,best=null;
      [-22,22,-40,40,-60,60,-82,82].forEach(function(dy){[0,-0.5,0.5,-1,1,-1.6,1.6].forEach(function(f){
        var cx=Math.min(Math.max(X+f*(w/2+8),X0+w/2+2),X1-w/2-2),t=dy<0?Y+dy-H:Y+dy,b=t+H,l=cx-w/2,r=cx+w/2,pen=Math.abs(dy)+Math.abs(cx-X)*0.6;
        if(t<Y0+2||b>Y1-2)pen+=5000;
        boxes.forEach(function(o){var ox=Math.min(r,o[2])-Math.max(l,o[0]),oy=Math.min(b,o[3])-Math.max(t,o[1]);if(ox>-4&&oy>-3)pen+=3000+ox*oy})
        dots.forEach(function(d,j){if(d[0]>l-6&&d[0]<r+6&&d[1]>t-6&&d[1]<b+6)pen+=j===i?4000:1500});
        pts.forEach(function(q){if(q[0]>l-2&&q[0]<r+2&&q[1]>t-2&&q[1]<b+2)pen+=60});
        var tail=[cx,dy<0?b:t];boxes.forEach(function(o){if(cross([X,Y],tail,o))pen+=2500});
        segs.forEach(function(sg){if(cross(sg[0],sg[1],[l,t,r,b]))pen+=2500});
        if(!best||pen<best.pen)best={pen:pen,dy:dy,cx:cx,box:[l,t,r,b]}})});
      boxes.push(best.box);segs.push([[X,Y],[best.cx,best.dy<0?best.box[3]:best.box[1]]]);
      out.push({x:m.x,y:ya.type==='log'?Math.log10(m.y):m.y,xref:'x',yref:'y',text:lines.map(esc).join('<br>'),showarrow:true,arrowhead:0,arrowwidth:1,arrowcolor:mut,
        ax:best.cx-X,ay:best.dy,xanchor:'center',yanchor:best.dy<0?'bottom':'top',font:{size:11,color:txt},
        bgcolor:D?'rgba(23,23,23,.88)':'rgba(255,255,255,.9)',borderpad:2})});
    return Plotly.relayout(gd,{annotations:band.concat(out)});
  }).then(function(){busy=false;VT_POST();if(again){again=false;return arrange()}},function(){busy=false});
}
var rt=null;addEventListener('resize',function(){clearTimeout(rt);rt=setTimeout(arrange,180)});
Plotly.newPlot(gd,traces,L,{responsive:true,displayModeBar:false}).then(arrange).then(VT_POST);
var cols,rows;
if(S.series.length===1||K==='donut'){var s0=S.series[0];cols=[S.xLabel||'',s0.name||S.yLabel||'Value'];rows=s0.x.map(function(x,i){return [x,s0.y[i]]})}
else{var keys=[],seen={};S.series.forEach(function(s){s.x.forEach(function(x){if(!seen[x]){seen[x]=1;keys.push(x)}})});
  cols=[S.xLabel||''].concat(S.series.map(function(s){return s.name}));
  rows=keys.map(function(k){return [k].concat(S.series.map(function(s){var i=s.x.indexOf(k);return i<0?null:s.y[i]}))})}
if(S.table){
  var det=document.createElement('details'),sum=document.createElement('summary');sum.textContent='\u2630 '+rows.length+' \u00d7 '+cols.length;det.appendChild(sum);
  document.getElementById('t').appendChild(det);VT_TABLE(det,cols,rows);
}
var img=function(fmt){var r=gd.getBoundingClientRect();Plotly.toImage(gd,{format:fmt,width:Math.round(r.width),height:Math.round(r.height),scale:fmt==='png'?2:1})
  .then(function(u){return fetch(u)}).then(function(r){return r.blob()}).then(function(b){VT_SAVE(b,fmt)})};
VT_TOOLBAR({layout:function(st){gd.style.height=(st.fs?Math.max(S.height,innerHeight-160):st.big?Math.round(S.height*1.75):S.height)+'px';Plotly.Plots.resize(gd).then(arrange)},
  downloads:[['PNG image',function(){img('png')}],['SVG image',function(){img('svg')}],['CSV data',function(){VT_CSV(cols,rows)}]]});
})();
"""

DIAGRAM_JS = r"""
var D=window.VT_DARK,cs=getComputedStyle(document.documentElement),C=function(n){return cs.getPropertyValue(n).trim()};
mermaid.initialize({startOnLoad:false,securityLevel:'strict',theme:'base',fontFamily:'system-ui,-apple-system,Segoe UI,Roboto,sans-serif',
  themeVariables:{darkMode:D,background:C('--bg'),primaryColor:D?'#1e3a5f':'#dbeafe',primaryTextColor:C('--text'),primaryBorderColor:C('--accent'),
  secondaryColor:D?'#3b2a1a':'#ffedd5',tertiaryColor:D?'#1f2a24':'#dcfce7',lineColor:C('--muted'),textColor:C('--text'),mainBkg:D?'#1e3a5f':'#dbeafe',
  nodeBorder:C('--accent'),clusterBkg:C('--card'),clusterBorder:C('--line'),edgeLabelBackground:C('--bg'),fontSize:'15px'},
  htmlLabels:false,flowchart:{htmlLabels:false,curve:'basis',padding:12},gantt:{barHeight:22,fontSize:12}});
function fix(s){return s.replace(/\[([^\]"\n]*[()À-ɏ:;,&\/#'][^\]"\n]*)\]/g,function(_,t){return '["'+t.replace(/"/g,"'")+'"]'})}
function clean(){document.querySelectorAll('body > :not(.vt)').forEach(function(n){n.remove()})}
async function draw(s){clean();var r=await mermaid.render('m'+Math.random().toString(36).slice(2),s);document.getElementById('d').innerHTML=r.svg;
  var svg=document.querySelector('#d svg');if(svg){var w=parseFloat(svg.style.maxWidth)||0;svg.style.maxWidth=w?Math.min(w,document.body.clientWidth-28)+'px':'100%';svg.style.width='100%';svg.style.height='auto'}}
try{await draw(SRC)}catch(e1){try{await draw(fix(SRC))}catch(e2){
  document.getElementById('e').innerHTML='<p class="err"></p><pre class="src"></pre>';
  document.querySelector('#e .err').textContent='Mermaid: '+(e1&&e1.message||e1);document.querySelector('#e .src').textContent=SRC}}
clean();
var SV=function(){return document.querySelector('#d svg')},W0=null;
VT_TOOLBAR({layout:function(st){var svg=SV();if(!svg)return;if(W0===null)W0=svg.style.maxWidth;
    if(st.fs){svg.style.maxWidth='none';svg.style.width='100%';svg.style.height=(innerHeight-150)+'px'}
    else if(st.big){svg.style.maxWidth='none';svg.style.width='100%';svg.style.height='auto'}
    else{svg.style.maxWidth=W0;svg.style.width='100%';svg.style.height='auto'}},
  downloads:[['PNG image',function(){SV()&&VT_PNG(SV())}],['SVG image',function(){SV()&&VT_SVG(SV())}],['Mermaid source',function(){VT_SAVE(new Blob([SRC],{type:'text/plain'}),'mmd')}]]});
VT_POST();
"""

CANVAS_JS = r"""
(function(){var svg=function(){return document.querySelector('.cv svg')},d=[];
if(svg())d.push(['PNG image',function(){VT_PNG(svg())}],['SVG image',function(){VT_SVG(svg())}]);d.push(['HTML page',VT_HTML]);
VT_TOOLBAR({layout:function(st){var s=svg();if(s)s.style.height=st.fs?(innerHeight-150)+'px':'auto'},downloads:d})})();
"""
