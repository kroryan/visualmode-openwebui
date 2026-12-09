"""
title: Visual Tools
author: kroryan
author_url: https://github.com/kroryan/visualmode-openwebui
funding_url: https://github.com/kroryan/visualmode-openwebui
icon_url: https://raw.githubusercontent.com/kroryan/visualmode-openwebui/main/docs/icon.png
description: Interactive visuals rendered right inside the chat, each one enlargeable, full-screen and downloadable (PNG/SVG/CSV) -- Plotly charts (line, area, bar, stacked, scatter, donut, funnel, waterfall, radar, treemap, sunburst, with phase bands and collision-free annotated pivots), heatmaps, Sankey flows, candlesticks with volume, timelines and Gantt charts, multi-panel dashboards, Mermaid diagrams, sortable comparison tables, KPI cards with gauges and free SVG/HTML canvases, plus a Markdown fallback for API clients. The model only supplies the data; the tool guarantees a clean, readable, colour-blind-safe render in light or dark mode.
version: 2.1.0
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

NUM_TEXT_RE = re.compile(r"^-?\d+(\.\d+)?$")
YEARISH_RE = re.compile(r"^(-?\d{1,5})(?:-(\d{1,2})(?:-(\d{1,2}))?)?(?:[ T][\d:]+)?$")


def _nice_date(v: Any) -> str:
    """Readable date label: "0001-01-01" -> "1", "-0500" -> "-500", "1348-01-01" -> "1348", "2024-03-01" -> "2024-03"."""
    t = str(v if v is not None else "").strip()
    m = YEARISH_RE.match(t)
    if not m or (m.group(0) != t):
        return t
    y = str(int(m.group(1)))
    mo, d = m.group(2), m.group(3)
    if (not mo or int(mo) == 1) and (not d or int(d) == 1):
        return y
    if not d or int(d) == 1:
        return f"{y}-{int(mo):02d}"
    return f"{y}-{int(mo):02d}-{int(d):02d}"


def _year_num(v: Any) -> Optional[float]:
    """1348, "1348", "-500", "200-01-01", "0000-01-01", "-0500-06-15" -> a (decimal) year; None if not a year/date."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if not isinstance(v, str):
        return None
    t = v.strip()
    if NUM_TEXT_RE.match(t):
        return float(t)
    m = YEARISH_RE.match(t)
    if not m:
        return None
    y = int(m.group(1))
    mo = min(max(int(m.group(2) or 1), 1), 12)
    d = min(max(int(m.group(3) or 1), 1), 31)
    return y + (mo - 1) / 12 + (d - 1) / 365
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
    for candidate in (text, _close_brackets(text), _escape_inner_quotes(text), _close_brackets(_escape_inner_quotes(text))):
        for parse in (json.loads, ast.literal_eval, _json_prefix):
            try:
                return parse(candidate)
            except Exception:
                pass
    raise ValueError(f"'{what}' is not valid JSON: {text[:120]}")


def _json_prefix(text: str) -> Any:
    """The JSON list/object at the start of text, ignoring junk after it (e.g. a literal \\r\\r a model appended)."""
    value, end = json.JSONDecoder().raw_decode(text)
    rest = text[end:].strip()
    if not isinstance(value, (list, dict)) or re.search(r"[\[\]{}\"]", rest):
        raise ValueError("not a clean JSON prefix")
    return value


def _escape_inner_quotes(text: str) -> str:
    """Escape quotes a model left unescaped inside a JSON string: "detail": "the "hunger years" began" -> valid JSON.
    A quote closes a string only if the next non-space character is , : ] } or the end."""
    out, in_str, esc, n = [], False, False, len(text)
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                j = i + 1
                while j < n and text[j] in " \t\r\n":
                    j += 1
                if j < n and text[j] not in ",:]}":
                    out.append('\\"')
                    continue
                in_str = False
        elif ch == '"':
            in_str = True
        out.append(ch)
    return "".join(out)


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
    # Years or dates a date axis cannot take ("1", "200", "-500", "200-01-01", "0000-01-01"): a numeric year axis,
    # not one category per value (which crowds the labels and puts unmatched markers at the end)
    if xs and all(_year_num(x) is not None for x in xs):
        return "numtext"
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
:root{--bg:#171717;--card:#1f1f1f;--line:#2e2e2e;--grid:#2a2a2a;--text:#efefef;--muted:#9c9c9c;--up:#0aac23;--down:#eb6263;--accent:#338ced;--warn:#d28e05}
:root.light{--bg:#ffffff;--card:#f7f7f7;--line:#e3e3e3;--grid:#ececec;--text:#191919;--muted:#666666;--up:#008a17;--down:#dc3c3d;--accent:#257de0;--warn:#c98a00}
*{box-sizing:border-box}html,body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.vt{padding:12px 14px 10px}.vt h2{font-size:16px;font-weight:600;margin:2px 0 8px}
.note{color:var(--muted);font-size:12px;margin:8px 0 0}
.bkey{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:12px;color:var(--text);margin:6px 0 0}.bkey:empty{display:none}.bkey i{color:var(--muted);font-style:normal}
details{margin-top:8px}summary{cursor:pointer;color:var(--muted);font-size:12px;user-select:none}
table{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}
th,td{padding:6px 10px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}
th{position:sticky;top:0;background:var(--card);font-weight:600;cursor:pointer}th:hover{color:var(--accent)}
td.n,th.n{text-align:right}td.yes{color:var(--up);font-weight:700}td.no{color:var(--down);font-weight:700}td.best{color:var(--up);font-weight:700;background:color-mix(in srgb,var(--up) 12%,transparent)}td.k{font-weight:600}tr:hover td{background:var(--card)}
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
window.VT_NUM=function(v){if(typeof v==='number')return v;if(v==null||v===''||v===true||v===false)return null;var f=parseFloat(String(v).replace(/[,%$€£ ]/g,'').replace('−','-'));return isNaN(f)?null:f};
window.VT_TABLE=function(el,cols,rows,opts){opts=opts||{};
  var t=document.createElement('table'),h=t.createTHead().insertRow(),b=t.createTBody(),dir={};
  var isB=function(v){return v===true||v===false||v==='✓'||v==='✗'};
  var num=cols.map(function(_,i){var any=false,ok=rows.length>0&&rows.every(function(r){var v=r[i];if(v===null||v===''||v===undefined)return true;if(isB(v))return false;any=true;return VT_NUM(v)!==null});return ok&&any});
  var best={};Object.keys(opts.best||{}).forEach(function(k){var i=cols.indexOf(k);if(i<0&&String(+k)===k)i=+k;var mode=String(opts.best[k]).toLowerCase();
    if(i>=0&&num[i]){var vals=rows.map(function(r){return VT_NUM(r[i])}).filter(function(v){return v!==null});if(vals.length)best[i]=mode.indexOf('min')===0?Math.min.apply(null,vals):Math.max.apply(null,vals)}});
  function fill(rs){b.innerHTML='';rs.forEach(function(r){var tr=b.insertRow();cols.forEach(function(_,i){var td=tr.insertCell(),v=r[i],cls=[];
    if(v===true||v==='✓'){td.textContent='✓';cls.push('yes')}else if(v===false||v==='✗'){td.textContent='✗';cls.push('no')}
    else td.textContent=(v===null||v===undefined)?'':(typeof v==='number'?v.toLocaleString(undefined,{maximumFractionDigits:4}):String(v));
    if(num[i])cls.push('n');if((i in best)&&VT_NUM(v)===best[i])cls.push('best');if(i===0&&opts.firstBold)cls.push('k');if(cls.length)td.className=cls.join(' ')})})}
  cols.forEach(function(c,i){var th=document.createElement('th');th.textContent=c;if(num[i])th.className='n';th.title='Sort';
    th.onclick=function(){dir[i]=!dir[i];var k=function(v){if(num[i]){var f=VT_NUM(v);return f===null?-Infinity:f}return String(v==null?'':v).toLowerCase()};
      fill(rows.slice().sort(function(a,z){var x=k(a[i]),y=k(z[i]);return (x>y?1:x<y?-1:0)*(dir[i]?1:-1)}))};h.appendChild(th)});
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


# ---------------------------------------------------------------- spec builders (shared by the tools and by dashboard)

CHART_KINDS = ("line", "area", "bar", "hbar", "stacked", "scatter", "donut", "funnel", "waterfall", "radar", "treemap", "sunburst")
KIND_ALIASES = {
    "pie": "donut", "doughnut": "donut", "column": "bar", "columns": "bar", "barh": "hbar", "horizontal": "hbar",
    "stacked_bar": "stacked", "stack": "stacked", "points": "scatter", "lines": "line", "spider": "radar", "polar": "radar",
    "bridge": "waterfall", "tree": "treemap", "hierarchy": "treemap", "pipeline": "funnel",
}


def _md_table(cols: list, rows: list, limit: int = 40) -> str:
    def cell(v):
        if v is True:
            return "✓"
        if v is False:
            return "✗"
        if isinstance(v, float):
            return f"{v:,.0f}" if v.is_integer() and abs(v) >= 1000 else f"{v:g}" if v.is_integer() else f"{v:,.4g}"
        return "" if v is None else str(v).replace("|", "\\|").replace("\n", " ")

    out = ["| " + " | ".join(cell(c) for c in cols) + " |", "|" + "---|" * len(cols)]
    out += ["| " + " | ".join(cell(v) for v in r) + " |" for r in rows[:limit]]
    if len(rows) > limit:
        out.append(f"\n_… {len(rows) - limit} more rows_")
    return "\n".join(out)


def _thin(xs: list, ys: list, cap: int) -> tuple[list, list]:
    if len(xs) <= cap:
        return xs, ys
    step = len(xs) / cap
    idx = sorted({int(i * step) for i in range(cap)} | {len(xs) - 1})
    return [xs[i] for i in idx], [ys[i] for i in idx]


def _tree(raw: Any) -> dict:
    """Hierarchy for treemap/sunburst from [[label, parent, value]], [{label, parent, value}] or nested {"A": {"A1": 3}}."""
    items: list[tuple[str, str, Optional[float]]] = []

    def walk(d: dict, parent: str) -> None:
        for k, v in d.items():
            if isinstance(v, dict):
                items.append((str(k), parent, None))
                walk(v, str(k))
            else:
                items.append((str(k), parent, _num(v)))

    if isinstance(raw, dict) and not {"label", "parent"} & set(raw):
        walk(raw, "")
    else:
        for it in raw or []:
            if isinstance(it, dict):
                items.append((str(it.get("label", it.get("name", ""))), str(it.get("parent") or ""), _num(it.get("value"))))
            elif isinstance(it, (list, tuple)) and len(it) >= 2:
                lab, par = str(it[0]), str(it[1] or "") if len(it) > 2 else ""
                val = _num(it[2]) if len(it) > 2 else _num(it[1])
                items.append((lab, par, val))
    if not items:
        raise ValueError("no hierarchy items; pass [[label, parent, value], ...] with parent \"\" for top level")
    ids, labels, parents, values, seen = [], [], [], [], {}
    for lab, par, val in items:
        pid = seen.get(par, "") if par else ""
        if par and par not in seen:  # parent mentioned but never listed: create it
            seen[par] = par
            ids.append(par); labels.append(par); parents.append(""); values.append(0)
            pid = par
        nid = f"{pid}/{lab}" if pid else lab
        seen.setdefault(lab, nid)
        ids.append(nid); labels.append(lab); parents.append(pid); values.append(val)
    children: dict[str, float] = {}
    for i, p in enumerate(parents):
        if p:
            children[p] = children.get(p, 0) + (values[i] or 0)
    total = all((values[ids.index(p)] or 0) >= s - 1e-9 for p, s in children.items())
    return {"ids": ids, "labels": labels, "parents": parents, "values": [v or 0 for v in values], "branch": "total" if total else "remainder"}


def _chart_spec(series: Any, kind: str, y_label: str, x_label: str, y_scale: str, bands: Any, markers: Any, height: int, max_points: int) -> tuple[dict, str]:
    kind = KIND_ALIASES.get((kind or "line").lower().strip(), (kind or "line").lower().strip())
    if kind not in CHART_KINDS:
        kind = "line"
    raw = _load(series, "series")
    base = {"kind": kind, "height": height, "palette": PALETTE, "yLabel": y_label, "xLabel": x_label, "bands": [], "markers": [],
            "series": [], "xKind": "category", "log": False}
    if kind in ("treemap", "sunburst"):
        tree = _tree(raw)
        base["tree"] = tree
        base["cols"], base["rows"] = ["Label", "Parent", "Value"], [[l, p.split("/")[-1], v] for l, p, v in zip(tree["labels"], tree["parents"], tree["values"])]
        return base, f"{kind}, {len(tree['labels'])} items"
    measure = None
    if kind == "waterfall":
        items = raw if isinstance(raw, list) else list((raw or {}).items())
        measure = []
        for it in items:
            tag = (it[2] if isinstance(it, (list, tuple)) and len(it) > 2 else it.get("type", "") if isinstance(it, dict) else "")
            measure.append("total" if str(tag).lower().startswith(("t", "sum", "net")) else "relative")
    data = _series(raw)
    band_list = _bands(_load(bands, "bands")) if bands else []
    marker_list = _markers(_load(markers, "markers")) if markers else []
    dropped = max(0, len(data) - MAX_SERIES)
    data = data[:MAX_SERIES]
    cap = max(50, int(max_points))
    for s in data:
        s["x"], s["y"] = _thin(s["x"], s["y"], cap)
    if kind in ("donut", "funnel", "waterfall"):
        data = data[:1]
    if marker_list and len(data) == 1 and kind in ("line", "area"):
        have = set(map(str, data[0]["x"]))  # the line must pass through the highs/lows it labels
        for m in marker_list:
            if str(m["x"]) not in have:
                data[0]["x"].append(m["x"])
                data[0]["y"].append(m["y"])
    x_kind = _x_kind(data) if kind not in ("donut", "funnel", "waterfall", "radar") else "category"
    if x_kind == "numtext":
        if kind in ("line", "area", "scatter"):  # convert the text numbers (and the bands/markers on them) to numbers
            x_kind = "linear"
            conv = lambda v: (lambda f: v if f is None else (int(f) if f.is_integer() else round(f, 3)))(_year_num(v))
            for s in data:
                s["x"] = [conv(x) for x in s["x"]]
            for b in band_list:
                for k in ("start", "end"):
                    if k in b:
                        b[k] = conv(b[k])
            for m in marker_list:
                m["x"] = conv(m["x"])
        else:
            x_kind = "category"
    if x_kind in ("date", "linear") and kind in ("line", "area", "scatter"):
        for s in data:
            pairs = sorted(zip(s["x"], s["y"]), key=lambda p: str(p[0]) if x_kind == "date" else float(p[0]))
            s["x"], s["y"] = [p[0] for p in pairs], [p[1] for p in pairs]
    ys = [y for s in data for y in s["y"] if y is not None]
    if not ys:
        raise ValueError("the series contain no numeric values; pass plain numbers like 1520, not text")
    log = y_scale == "log" or (y_scale == "auto" and kind in ("line", "area", "scatter") and min(ys) > 0 and max(ys) / min(ys) >= 30)
    if log and min(ys) <= 0:
        log = False
    if kind == "bar" and x_kind == "category" and data:
        cats = data[0]["x"]
        if len(cats) > 10 or max((len(str(c)) for c in cats), default=0) > 12:
            kind = "hbar"
            base["kind"] = kind
    if kind == "hbar" and data:
        base["height"] = max(height, 70 + 32 * len(data[0]["x"]) * (1 if len(data) == 1 else min(len(data), 3) * 0.7))
    base.update({"series": data, "xKind": x_kind, "log": log, "bands": band_list, "markers": marker_list})
    if measure is not None:
        base["measure"] = (measure + ["relative"] * len(data[0]["x"]))[: len(data[0]["x"])]
    if len(data) == 1:
        base["cols"] = [x_label or "", data[0]["name"] or y_label or "Value"]
        base["rows"] = [[x, y] for x, y in zip(data[0]["x"], data[0]["y"])]
    else:
        keys: list = []
        for s in data:
            keys += [x for x in s["x"] if x not in keys]
        base["cols"] = [x_label or ""] + [s["name"] for s in data]
        base["rows"] = [[k] + [s["y"][s["x"].index(k)] if k in s["x"] else None for s in data] for k in keys]
    info = f"{kind}, {len(data)} series, {sum(len(s['x']) for s in data)} points"
    if log:
        info += ", log scale"
    if band_list:
        info += f", {len(band_list)} shaded periods"
    if dropped:
        info += f"; {dropped} extra series dropped (max {MAX_SERIES})"
    return base, info


def _heat_spec(x: Any, y: Any, values: Any, z_label: str, x_label: str, y_label: str, height: int) -> tuple[dict, str]:
    vals = _load(values, "values")
    xs = [str(v) for v in (_load(x, "x") or [])] if x else []
    ys = [str(v) for v in (_load(y, "y") or [])] if y else []
    if vals and isinstance(vals, list) and all(isinstance(r, (list, tuple)) and len(r) == 3 and not isinstance(r[2], (list, tuple)) for r in vals) and not (xs and ys and len(vals) == len(ys) and all(len(r) == len(xs) for r in vals)):
        xs = xs or list(dict.fromkeys(str(r[0]) for r in vals))  # triplets [x, y, value] -> matrix
        ys = ys or list(dict.fromkeys(str(r[1]) for r in vals))
        grid = {(str(r[0]), str(r[1])): _num(r[2]) for r in vals}
        z = [[grid.get((cx, cy)) for cx in xs] for cy in ys]
    elif isinstance(vals, dict):  # {"row": {"col": v}}
        ys = ys or [str(k) for k in vals]
        xs = xs or list(dict.fromkeys(str(c) for r in vals.values() for c in (r or {})))
        z = [[_num((vals.get(cy) or {}).get(cx)) for cx in xs] for cy in ys]
    else:
        z = [[_num(v) for v in (r or [])] for r in (vals or [])]
        ys = ys or [str(i + 1) for i in range(len(z))]
        xs = xs or [str(i + 1) for i in range(max((len(r) for r in z), default=0))]
        z = [(r + [None] * len(xs))[: len(xs)] for r in z][: len(ys)]
    if not z or not any(v is not None for r in z for v in r):
        raise ValueError("'values' has no numbers; pass a matrix with one row per y label")
    spec = {"kind": "heatmap", "height": height, "palette": PALETTE, "heat": {"x": xs, "y": ys, "z": z}, "zLabel": z_label,
            "xLabel": x_label, "yLabel": y_label, "series": [], "bands": [], "markers": [], "xKind": "category", "log": False,
            "cols": [""] + xs, "rows": [[cy] + r for cy, r in zip(ys, z)]}
    return spec, f"heatmap {len(ys)} x {len(xs)}"


def _flow_spec(links: Any, nodes: Any, height: int) -> tuple[dict, str]:
    raw = _load(links, "links") or []
    names = [str(n) for n in (_load(nodes, "nodes") or [])] if nodes else []
    src, dst, val = [], [], []

    def idx(v):
        if isinstance(v, (int, float)) and not isinstance(v, bool) and names and 0 <= int(v) < len(names):
            return int(v)
        v = str(v)
        if v not in names:
            names.append(v)
        return names.index(v)

    for l in raw:
        if isinstance(l, dict):
            a, b, v = l.get("source", l.get("from")), l.get("target", l.get("to")), l.get("value")
        elif isinstance(l, (list, tuple)) and len(l) >= 3:
            a, b, v = l[0], l[1], l[2]
        else:
            continue
        n = _num(v)
        if n is None or n <= 0:
            continue
        src.append(idx(a)); dst.append(idx(b)); val.append(n)
    if not val:
        raise ValueError("no valid links; pass [[source, target, value], ...] with positive numbers")
    spec = {"kind": "sankey", "height": height, "palette": PALETTE, "sankey": {"nodes": names, "src": src, "dst": dst, "val": val},
            "series": [], "bands": [], "markers": [], "xKind": "category", "log": False,
            "cols": ["From", "To", "Value"], "rows": [[names[a], names[b], v] for a, b, v in zip(src, dst, val)]}
    return spec, f"flow diagram, {len(names)} nodes, {len(val)} links"


def _candle_spec(data: Any, y_label: str, y_scale: str, bands: Any, markers: Any, height: int) -> tuple[dict, str]:
    raw = _load(data, "data") or []
    rows = []
    for r in raw:
        if isinstance(r, dict):
            g = lambda *ks: next((r[k] for k in ks if k in r), None)
            rows.append([_norm_x(g("date", "x", "time", "t")), _num(g("open", "o")), _num(g("high", "h")), _num(g("low", "l")), _num(g("close", "c")), _num(g("volume", "v"))])
        elif isinstance(r, (list, tuple)) and len(r) >= 5:
            rows.append([_norm_x(r[0]), _num(r[1]), _num(r[2]), _num(r[3]), _num(r[4]), _num(r[5]) if len(r) > 5 else None])
    rows = sorted((r for r in rows if None not in r[1:5]), key=lambda r: str(r[0]))
    if not rows:
        raise ValueError("no valid rows; pass [[date, open, high, low, close, volume?], ...]")
    has_v = any(r[5] is not None for r in rows)
    lows = [r[3] for r in rows]
    log = y_scale == "log" and min(lows) > 0
    candle = {"x": [r[0] for r in rows], "o": [r[1] for r in rows], "h": [r[2] for r in rows], "l": lows, "c": [r[4] for r in rows],
              "v": [r[5] or 0 for r in rows] if has_v else None}
    spec = {"kind": "candle", "height": height, "palette": PALETTE, "candle": candle, "yLabel": y_label, "xLabel": "",
            "series": [{"name": "", "x": candle["x"], "y": candle["c"]}], "xKind": "date", "log": log,
            "bands": _bands(_load(bands, "bands")) if bands else [], "markers": _markers(_load(markers, "markers")) if markers else [],
            "cols": ["Date", "Open", "High", "Low", "Close"] + (["Volume"] if has_v else []),
            "rows": [r[:5] + ([r[5]] if has_v else []) for r in rows]}
    return spec, f"candlestick, {len(rows)} periods{' with volume' if has_v else ''}"


def _events(raw: Any) -> list[dict]:
    out = []
    for e in raw or []:
        if isinstance(e, dict):
            out.append({"date": _norm_x(e.get("date") or e.get("when") or e.get("start") or ""), "start": _norm_x(e.get("start") or ""),
                        "end": _norm_x(e.get("end") or e.get("until") or ""), "label": str(e.get("label") or e.get("title") or e.get("name") or e.get("event") or ""),
                        "detail": str(e.get("detail") or e.get("description") or ""), "group": str(e.get("group") or e.get("category") or ""),
                        "tone": str(e.get("tone") or "")})
        elif isinstance(e, (list, tuple)) and len(e) >= 2:
            if len(e) >= 3 and isinstance(e[1], str) and DATE_RE.match(str(e[1]).strip()):  # [start, end, label, group?]
                out.append({"date": _norm_x(e[0]), "start": _norm_x(e[0]), "end": _norm_x(e[1]), "label": str(e[2]), "detail": "", "group": str(e[3]) if len(e) > 3 else "", "tone": ""})
            else:  # [date, label, detail?]
                out.append({"date": _norm_x(e[0]), "start": "", "end": "", "label": str(e[1]), "detail": str(e[2]) if len(e) > 2 else "", "group": "", "tone": ""})
    return [e for e in out if e["label"]]


def _timeline_parts(events: Any, height: int) -> tuple[str, Any, str]:
    """('gantt', spec, info) when events have start/end, else ('list', html, info)."""
    ev = _events(_load(events, "events"))
    if not ev:
        raise ValueError("no events; pass [{\"date\": \"2020-03-01\", \"label\": \"...\", \"detail\": \"...\"}] or tasks with start/end")
    tasks = [e for e in ev if e["start"] and e["end"]]
    if tasks:
        ms = [{"date": e["date"], "label": e["label"]} for e in ev if not (e["start"] and e["end"]) and e["date"]]
        spec = {"kind": "gantt", "height": max(height, 120 + 34 * len(tasks)) if len(tasks) > 8 else height, "palette": PALETTE,
                "gantt": {"tasks": [{"name": t["label"], "start": t["start"], "end": t["end"], "group": t["group"]} for t in tasks], "milestones": ms},
                "series": [], "bands": [], "markers": [], "xKind": "date", "log": False, "yLabel": "", "xLabel": "",
                "cols": ["Task", "Start", "End", "Group"], "rows": [[t["label"], t["start"], t["end"], t["group"]] for t in tasks]}
        return "gantt", spec, f"gantt chart, {len(tasks)} tasks, {len(ms)} milestones"
    ev = sorted(ev, key=lambda e: (_year_num(e["date"]) is None, _year_num(e["date"]) or 0, str(e["date"])))
    groups = list(dict.fromkeys(e["group"] for e in ev if e["group"]))
    items = []
    for e in ev:
        color = ("var(--up)" if e["tone"] == "up" else "var(--down)" if e["tone"] == "down" else
                 f"var(--s{groups.index(e['group']) % 8})" if e["group"] else "var(--accent)")
        items.append(
            f'<li><div class="td">{_esc(_nice_date(e["date"]))}</div><div class="tdot" style="background:{color}"></div>'
            f'<div class="tb2"><div class="tl">{_esc(e["label"])}</div>'
            + (f'<div class="tx">{_esc(e["detail"])}</div>' if e["detail"] else "")
            + (f'<div class="tg" style="color:{color}">{_esc(e["group"])}</div>' if e["group"] else "")
            + "</div></li>"
        )
    return "list", f'<ol class="tline">{"".join(items)}</ol>', f"timeline, {len(ev)} events"


TIMELINE_CSS = (
    "<style>:root{" + "".join(f"--s{i}:{c};" for i, c in enumerate(PALETTE["dark"])) + "}"
    ":root.light{" + "".join(f"--s{i}:{c};" for i, c in enumerate(PALETTE["light"])) + "}"
    ".tline{list-style:none;margin:4px 0 0;padding:0;position:relative}"
    ".tline li{display:grid;grid-template-columns:86px 12px 1fr;gap:10px;align-items:start;padding:0 0 14px;position:relative}"
    ".tline li:before{content:'';position:absolute;left:101px;top:16px;bottom:-2px;width:2px;background:var(--line)}"
    ".tline li:last-child:before{display:none}.td{color:var(--muted);font-size:12px;font-variant-numeric:tabular-nums;padding-top:1px;text-align:right;white-space:nowrap}"
    ".tdot{width:12px;height:12px;border-radius:50%;margin-top:3px;box-shadow:0 0 0 3px var(--bg);position:relative;z-index:1}"
    ".tl{font-weight:600}.tx{color:var(--muted);font-size:13px;margin-top:1px}.tg{font-size:11px;font-weight:600;margin-top:2px}"
    ":fullscreen .tline{font-size:16px}:fullscreen .td{font-size:14px}</style>"
)

CARD_CSS = (
    ".kgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}"
    ".kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;min-width:0}"
    ".kl{color:var(--muted);font-size:12px}.kv{font-size:24px;font-weight:650;margin:2px 0;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}"
    ".kc{font-size:13px;font-weight:600}.kh{color:var(--muted);font-size:12px;margin-top:2px}"
    ".kg{display:block;width:100%;max-width:170px;margin:4px auto -6px}.kg .bgarc{stroke:var(--line)}.kpi.g .kv{text-align:center;font-size:22px}.kpi.g .kh,.kpi.g .kc{text-align:center}"
    ".kbar{height:6px;border-radius:3px;background:var(--line);margin:6px 0 2px;overflow:hidden}.kbar>i{display:block;height:100%;border-radius:3px}"
    ":fullscreen .kpi{padding:18px 22px}:fullscreen .kl{font-size:14px}:fullscreen .kv{font-size:36px}:fullscreen .kc{font-size:16px}:fullscreen .kh{font-size:14px}"
)


def _cards(items: Any) -> tuple[str, list[dict]]:
    data = _load(items, "items")
    if isinstance(data, dict):
        data = [{"label": k, "value": v} for k, v in data.items()]
    cards, plain = [], []
    for it in (data or [])[:12]:
        if isinstance(it, (list, tuple)) and len(it) >= 2:
            it = {"label": it[0], "value": it[1], "change": it[2] if len(it) > 2 else ""}
        if not isinstance(it, dict):
            continue
        plain.append(it)
        change = str(it.get("change") or it.get("delta") or "").strip()
        sign = 1 if change.startswith("+") else -1 if change[:1] in "-−" else 0
        good = sign * (1 if it.get("good", True) is not False else -1)
        arrow = "▲ " if sign > 0 else "▼ " if sign < 0 else ""
        tone = "var(--up)" if good > 0 else "var(--down)" if good < 0 else "var(--muted)"
        vmax, vmin = _num(it.get("max")), _num(it.get("min")) or 0
        vnum = _num(it.get("progress", it.get("value")))
        gauge = ""
        cls = "kpi"
        if vmax is not None and vnum is not None and vmax > vmin:
            frac = max(0.0, min(1.0, (vnum - vmin) / (vmax - vmin)))
            col = {"up": "var(--up)", "down": "var(--down)", "warn": "var(--warn)"}.get(str(it.get("tone", "")), "var(--accent)")
            if str(it.get("style", "gauge")) == "bar":
                gauge = f'<div class="kbar"><i style="width:{frac * 100:.1f}%;background:{col}"></i></div>'
            else:
                cls += " g"
                gauge = (f'<svg class="kg" viewBox="0 0 120 68" role="img" aria-label="{frac * 100:.0f}%">'
                         f'<path class="bgarc" d="M12 60 A48 48 0 0 1 108 60" fill="none" stroke-width="10" stroke-linecap="round"/>'
                         f'<path d="M12 60 A48 48 0 0 1 108 60" fill="none" stroke="{col}" stroke-width="10" stroke-linecap="round" pathLength="100" stroke-dasharray="{frac * 100:.2f} 100"/></svg>')
        value_html = f'<div class="kv">{_esc(it.get("value"))}</div>'
        cards.append(
            f'<div class="{cls}"><div class="kl">{_esc(it.get("label"))}</div>'
            + (gauge + value_html if "g" in cls.split() else value_html + gauge)
            + (f'<div class="kc" style="color:{tone}">{arrow}{_esc(change.lstrip("+"))}</div>' if change else "")
            + (f'<div class="kh">{_esc(it.get("hint"))}</div>' if it.get("hint") else "")
            + "</div>"
        )
    if not cards:
        raise ValueError("'items' has no cards")
    return f'<div class="kgrid">{"".join(cards)}</div>', plain


def _cards_md(plain: list[dict]) -> str:
    out = []
    for it in plain:
        extra = " ".join(x for x in (str(it.get("change") or ""), f"(of {it['max']})" if it.get("max") is not None else "") if x)
        out.append(f"- **{it.get('label', '')}**: {it.get('value', '')}{' ' + extra if extra else ''}{' — ' + str(it['hint']) if it.get('hint') else ''}")
    return "\n".join(out)


def _table_data(columns: Any, rows: Any) -> tuple[list, list]:
    cols = [str(c) for c in (_load(columns, "columns") or [])] if columns else []
    raw_rows = _load(rows, "rows") or []
    if raw_rows and isinstance(raw_rows[0], dict):
        cols = cols or list(raw_rows[0].keys())
        raw_rows = [[r.get(c) for c in cols] for r in raw_rows]
    if not cols:
        raise ValueError("'columns' is empty")
    return cols, [list(r)[: len(cols)] + [None] * (len(cols) - len(r)) for r in raw_rows if isinstance(r, (list, tuple))]


def _browser(md: Any) -> bool:
    """Rich embeds need the Open WebUI web client; API callers (no socket session) get Markdown instead."""
    if not isinstance(md, dict):
        return True
    return bool(md.get("session_id"))


class Tools:
    class Valves(BaseModel):
        theme: str = Field(default="auto", description="auto = follow the theme Open WebUI is showing (falls back to the device setting); dark or light to force one")
        chart_height: int = Field(default=420, description="Chart height in pixels (width is always responsive)")
        show_data_table: bool = Field(default=True, description="Add a collapsible, sortable data table under every chart")
        max_points: int = Field(default=5000, description="Maximum points per series (extra points are evenly thinned)")
        plotly_url: str = Field(default="https://cdn.jsdelivr.net/npm/plotly.js-dist-min@2.35.2/plotly.min.js", description="Plotly bundle URL")
        text_fallback: bool = Field(default=True, description="When the caller is not the Open WebUI web app (API/bots), return Markdown instead of an HTML embed")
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

    # ------------------------------------------------------------ shared helpers

    def _h(self) -> int:
        return max(220, int(self.valves.chart_height))

    def _plotly_head(self) -> str:
        return f'<script src="{_esc(self.valves.plotly_url)}"></script>'

    def _text_only(self, md: Any) -> bool:
        return bool(self.valves.text_fallback) and not _browser(md)

    @staticmethod
    def _as_text(title: str, body: str, note: str = "") -> str:
        return ("This client cannot show rich visuals. Include this Markdown in your answer, then explain it in the user's language:\n\n"
                f"**{title}**\n\n{body}" + (f"\n\n_{note}_" if note else ""))

    async def _chart_embed(self, title: str, spec: dict, info: str, note: str, event_call, user, emitter, label: str = "Chart"):
        spec = dict(spec, table=bool(self.valves.show_data_table), cid="c", tid="t")
        body = f'<div id="c" style="width:100%;height:{spec["height"]}px"></div><div id="t"></div><script>{CHART_JS}VT_CHART({_js(spec)})</script>'
        await self._status(emitter, f"{label} ready", True)
        page = _page(title, body, await self._theme(event_call, user), self._plotly_head(), note)
        return _embed(page, f"{label} '{title}' ({info}) was rendered." + AFTER)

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
        __metadata__: Optional[dict] = None,
    ):
        """
        Draw an interactive chart in the chat. Use it for ANY numeric data: values over time, cycles, comparisons, rankings, shares, budgets, conversion steps, multi-criteria scores, hierarchies. You only pass data; styling is automatic.
        :param title: Short chart title with the unit, in the user's language, e.g. "Gold 1971-2026 (USD/oz)".
        :param series: JSON data. One series: [["2020-01-01", 1520], ["2021-01-01", 1890]]. Several: [{"name": "Gold", "points": [["2020-01-01", 1520], ...]}, {"name": "Silver", "points": [...]}]. Categories: [["Spain", 48], ["France", 68]]. waterfall: [["Revenue", 500], ["Costs", -320], ["Profit", 180, "total"]]. radar: one series per item over the same criteria, e.g. [{"name": "Phone A", "points": [["Camera", 8], ["Battery", 6]]}]. treemap/sunburst: [[label, parent, value]] with parent "" for top level, e.g. [["Europe", "", 0], ["Spain", "Europe", 48]]. Dates must be ISO (YYYY, YYYY-MM or YYYY-MM-DD); values plain numbers. Max 8 series.
        :param kind: line, area, bar, hbar (horizontal bars, best for rankings/long labels), stacked (stacked bars), scatter, donut (shares of a whole), funnel (conversion steps), waterfall (how a total builds up from + and - steps), radar (compare items over several criteria), treemap or sunburst (part-of-whole hierarchy).
        :param y_label: Value axis title with unit, e.g. "USD/oz" or "%".
        :param x_label: X axis title (optional; leave empty for dates).
        :param y_scale: auto (log when values span more than 30x), linear or log.
        :param bands: Optional JSON list of shaded periods behind a time chart, e.g. cycles or phases: [["1971-08-15", "1980-01-21", "+2330%"], ["1980-01-21", "1999-07-20", "-70%"]]. Labels starting with + are green, with - red.
        :param markers: Optional JSON list of labelled key points (exact peaks, lows, events, with their real values from your sources), 3-8 items; on a single line they are added to the line so it passes through them: [["1980-01-21", 850, "Peak 1980"], ["1999-07-20", 253, "Low 1999"]].
        :param note: Optional source or caveat shown under the chart, e.g. "Approximate yearly closes".
        :return: The chart, embedded in the chat.
        """
        await self._status(__event_emitter__, "Drawing chart…")
        try:
            spec, info = _chart_spec(series, kind, y_label, x_label, y_scale, bands, markers, self._h(), self.valves.max_points)
        except Exception as e:
            await self._status(__event_emitter__, "Chart data could not be read", True)
            return f"Error: {e}. Call chart again with valid JSON as shown in the parameter descriptions."
        if self._text_only(__metadata__):
            return self._as_text(title, _md_table(spec.get("cols", []), spec.get("rows", [])), note)
        return await self._chart_embed(title, spec, info, note, __event_call__, __user__, __event_emitter__)

    # ------------------------------------------------------------ heatmap

    async def heatmap(
        self, title: str, values: str, x: str = "", y: str = "", z_label: str = "", x_label: str = "", y_label: str = "", note: str = "",
        __event_emitter__: Emitter = None, __event_call__: Optional[Callable] = None, __user__: Optional[dict] = None, __metadata__: Optional[dict] = None,
    ):
        """
        Draw a heatmap: a grid of coloured cells for values across two dimensions (e.g. returns by month and year, activity by weekday and hour, correlation matrices, scores by item and criterion). Negative/positive values get a red-to-blue diverging scale automatically.
        :param title: Short title with the unit, in the user's language.
        :param values: JSON matrix, one row per y label: [[1.2, -0.4, 3.1], [0.8, 2.2, -1.5]]. Also accepted: triplets [["Jan", "2024", 1.2], ...] (x, y, value) or {"2024": {"Jan": 1.2, "Feb": -0.4}}.
        :param x: JSON list of column labels, e.g. ["Jan", "Feb", "Mar"].
        :param y: JSON list of row labels, e.g. ["2024", "2025"].
        :param z_label: Unit of the values, shown on the colour bar, e.g. "%".
        :param x_label: Optional x axis title.
        :param y_label: Optional y axis title.
        :param note: Optional source or caveat.
        :return: The heatmap, embedded in the chat.
        """
        try:
            spec, info = _heat_spec(x, y, values, z_label, x_label, y_label, self._h())
        except Exception as e:
            return f"Error: {e}."
        if self._text_only(__metadata__):
            return self._as_text(title, _md_table(spec["cols"], spec["rows"]), note)
        rows = len(spec["heat"]["y"])
        spec["height"] = max(self._h(), min(900, 70 + 30 * rows))
        return await self._chart_embed(title, spec, info, note, __event_call__, __user__, __event_emitter__, "Heatmap")

    # ------------------------------------------------------------ flow (sankey)

    async def flow(
        self, title: str, links: str, nodes: str = "", note: str = "",
        __event_emitter__: Emitter = None, __event_call__: Optional[Callable] = None, __user__: Optional[dict] = None, __metadata__: Optional[dict] = None,
    ):
        """
        Draw a flow (Sankey) diagram: how quantities move between stages or categories, e.g. budget allocation, energy flows, income to expenses, traffic sources to conversions, migration between groups.
        :param title: Short title with the unit, in the user's language.
        :param links: JSON list of [source, target, value] with names, e.g. [["Salary", "Budget", 3000], ["Budget", "Rent", 1100], ["Budget", "Savings", 600]]. Values must be positive numbers.
        :param nodes: Optional JSON list of node names when links use numeric indices instead of names.
        :param note: Optional source or caveat.
        :return: The flow diagram, embedded in the chat.
        """
        try:
            spec, info = _flow_spec(links, nodes, self._h())
        except Exception as e:
            return f"Error: {e}."
        if self._text_only(__metadata__):
            return self._as_text(title, "\n".join(f"- {a} → {b}: {v:,.4g}" for a, b, v in spec["rows"]), note)
        spec["height"] = max(self._h(), min(800, 60 + 26 * len(spec["sankey"]["nodes"])))
        return await self._chart_embed(title, spec, info, note, __event_call__, __user__, __event_emitter__, "Flow diagram")

    # ------------------------------------------------------------ candlestick

    async def candlestick(
        self, title: str, data: str, y_label: str = "", y_scale: str = "linear", bands: str = "", markers: str = "", note: str = "",
        __event_emitter__: Emitter = None, __event_call__: Optional[Callable] = None, __user__: Optional[dict] = None, __metadata__: Optional[dict] = None,
    ):
        """
        Draw an OHLC candlestick chart (open, high, low, close per period, optional volume bars) for stocks, crypto, commodities or FX. Supports shaded phases and labelled highs/lows like chart.
        :param title: Short title with the ticker and unit, in the user's language, e.g. "BTC/USD daily".
        :param data: JSON list of [date, open, high, low, close] or [date, open, high, low, close, volume] with ISO dates and plain numbers, e.g. [["2024-01-02", 100, 110, 98, 105, 12000], ...].
        :param y_label: Price axis title, e.g. "USD".
        :param y_scale: linear or log.
        :param bands: Optional JSON list of shaded periods: [["2024-01-01", "2024-03-01", "+18%"]].
        :param markers: Optional JSON list of labelled points: [["2024-02-14", 118, "High"]].
        :param note: Optional source or caveat.
        :return: The candlestick chart, embedded in the chat.
        """
        try:
            spec, info = _candle_spec(data, y_label, y_scale, bands, markers, self._h())
        except Exception as e:
            return f"Error: {e}."
        if self._text_only(__metadata__):
            return self._as_text(title, _md_table(spec["cols"], spec["rows"]), note)
        return await self._chart_embed(title, spec, info, note, __event_call__, __user__, __event_emitter__, "Candlestick chart")

    # ------------------------------------------------------------ timeline / gantt

    async def timeline(
        self, title: str, events: str, note: str = "",
        __event_emitter__: Emitter = None, __event_call__: Optional[Callable] = None, __user__: Optional[dict] = None, __metadata__: Optional[dict] = None,
    ):
        """
        Show a chronology or a schedule. Events with a single date become a clean vertical timeline (history, biographies, project milestones); events with start and end become a Gantt chart (plans, roadmaps, phases), where single-date events are drawn as milestones.
        :param title: Short title in the user's language.
        :param events: JSON list. Timeline: [{"date": "1971-08-15", "label": "End of Bretton Woods", "detail": "Gold floats freely", "group": "Policy"}]. Gantt: [{"label": "Design", "start": "2026-01-05", "end": "2026-02-10", "group": "Phase 1"}, {"date": "2026-03-01", "label": "Launch"}]. Use ISO dates; "group" (optional) colours items by category; "tone": "up"/"down" colours a timeline event green/red.
        :param note: Optional source or caveat.
        :return: The timeline, embedded in the chat.
        """
        try:
            mode, part, info = _timeline_parts(events, self._h())
        except Exception as e:
            return f"Error: {e}."
        if self._text_only(__metadata__):
            ev = _events(_load(events, "events"))
            lines = [f"- **{e['start']} → {e['end']}** {e['label']}" if e["start"] and e["end"] else f"- **{e['date']}** {e['label']}{' — ' + e['detail'] if e['detail'] else ''}" for e in ev]
            return self._as_text(title, "\n".join(lines), note)
        if mode == "gantt":
            return await self._chart_embed(title, part, info, note, __event_call__, __user__, __event_emitter__, "Gantt chart")
        body = f'{part}<script>VT_TOOLBAR({{layout:false,downloads:[["HTML page",VT_HTML]]}})</script>'
        await self._status(__event_emitter__, "Timeline ready", True)
        return _embed(_page(title, body, await self._theme(__event_call__, __user__), TIMELINE_CSS, note), f"Timeline '{title}' ({info}) was rendered." + AFTER)

    # ------------------------------------------------------------ dashboard

    async def dashboard(
        self, title: str, panels: str, note: str = "",
        __event_emitter__: Emitter = None, __event_call__: Optional[Callable] = None, __user__: Optional[dict] = None, __metadata__: Optional[dict] = None,
    ):
        """
        Build one dashboard that combines several visuals in a responsive grid: KPI cards, charts of any kind, heatmaps, flows, candlesticks, Gantt charts, tables and short text. Use it for overviews and reports where several views belong together (e.g. KPIs on top, two charts side by side, a table below).
        :param title: Dashboard title in the user's language.
        :param panels: JSON list of panels, 2-8 recommended, each with "type" and the same fields as the matching tool: {"type": "stats", "items": [...]}, {"type": "chart", "title": "...", "series": [...], "kind": "line", "y_label": "..."}, {"type": "heatmap", "title": "...", "values": [[...]], "x": [...], "y": [...]}, {"type": "flow", "title": "...", "links": [...]}, {"type": "candlestick", "title": "...", "data": [...]}, {"type": "timeline", "title": "...", "events": [...]}, {"type": "table", "title": "...", "columns": [...], "rows": [...], "best": {...}}, {"type": "text", "title": "...", "text": "..."}. Optional "width": "full" or "half" (charts default to half when there are several).
        :param note: Optional source or caveat for the whole dashboard.
        :return: The dashboard, embedded in the chat.
        """
        try:
            items = _load(panels, "panels")
        except Exception as e:
            return f"Error: {e}."
        if isinstance(items, dict):
            items = items.get("panels") or [items]
        items = [p for p in (items or []) if isinstance(p, dict)][:12]
        if not items:
            return "Error: 'panels' is empty; pass a JSON list of panels with a \"type\" each."
        await self._status(__event_emitter__, "Building dashboard…")
        charty = ("chart", "heatmap", "flow", "sankey", "candlestick", "candle", "gantt")
        n_charts = sum(1 for p in items if str(p.get("type", "")).lower() in charty or (str(p.get("type", "")).lower() == "timeline"))
        ph = max(240, int(self._h() * 0.78))
        html_parts, scripts, md, infos, has_chart = [], [], [], [], False
        for i, p in enumerate(items):
            t = str(p.get("type", "")).lower().strip()
            ptitle = str(p.get("title") or "")
            pnote = str(p.get("note") or "")
            width = str(p.get("width") or ("half" if t in charty and n_charts > 1 else "full"))
            width = "half" if width.startswith("h") else "full"
            head = f"<h3>{_esc(ptitle)}</h3>" if ptitle else ""
            foot = f'<p class="note">{_esc(pnote)}</p>' if pnote else ""
            try:
                spec = None
                if t == "chart":
                    spec, info = _chart_spec(p.get("series", p.get("data")), p.get("kind", "line"), str(p.get("y_label", "")), str(p.get("x_label", "")),
                                             str(p.get("y_scale", "auto")), p.get("bands"), p.get("markers"), ph, self.valves.max_points)
                elif t == "heatmap":
                    spec, info = _heat_spec(p.get("x"), p.get("y"), p.get("values"), str(p.get("z_label", "")), str(p.get("x_label", "")), str(p.get("y_label", "")), ph)
                elif t in ("flow", "sankey"):
                    spec, info = _flow_spec(p.get("links"), p.get("nodes"), ph)
                elif t in ("candlestick", "candle"):
                    spec, info = _candle_spec(p.get("data"), str(p.get("y_label", "")), str(p.get("y_scale", "linear")), p.get("bands"), p.get("markers"), ph)
                elif t in ("timeline", "gantt"):
                    mode, part, info = _timeline_parts(p.get("events", p.get("tasks")), ph)
                    if mode == "gantt":
                        spec = part
                    else:
                        html_parts.append(f'<section class="panel {width}">{head}{part}{foot}</section>')
                        md.append(f"**{ptitle}**\n" + "\n".join(f"- {e['date']}: {e['label']}" for e in _events(_load(p.get("events"), "events"))))
                elif t in ("stats", "kpi", "cards", "metrics"):
                    cards, plain = _cards(p.get("items"))
                    html_parts.append(f'<section class="panel full">{head}{cards}{foot}</section>')
                    md.append((f"**{ptitle}**\n" if ptitle else "") + _cards_md(plain))
                    info = f"{len(plain)} KPI cards"
                elif t == "table":
                    cols, rows = _table_data(p.get("columns"), p.get("rows"))
                    best = _load(p.get("best"), "best") if p.get("best") else {}
                    html_parts.append(f'<section class="panel {width}">{head}<div id="t{i}"></div>{foot}</section>')
                    scripts.append(f'VT_TABLE(document.getElementById("t{i}"),{_js(cols)},{_js(rows)},{_js({"best": best or {}, "firstBold": True})});')
                    md.append((f"**{ptitle}**\n\n" if ptitle else "") + _md_table(cols, rows))
                    info = f"table {len(rows)}x{len(cols)}"
                elif t in ("text", "markdown", "note"):
                    txt = _esc(p.get("text") or p.get("content") or "").replace("\n", "<br>")
                    html_parts.append(f'<section class="panel {width} txt">{head}<p>{txt}</p>{foot}</section>')
                    md.append((f"**{ptitle}**\n" if ptitle else "") + str(p.get("text") or ""))
                    info = "text"
                else:
                    raise ValueError(f"unknown panel type '{t}'")
                if spec is not None:
                    has_chart = True
                    spec.update(cid=f"c{i}", panel=True, table=False, bgVar="--card")
                    html_parts.append(f'<section class="panel {width}">{head}<div id="c{i}" style="width:100%;height:{spec["height"]}px"></div>{foot}</section>')
                    scripts.append(f"P.push([VT_CHART({_js(spec)}),{spec['height']}]);")
                    md.append((f"**{ptitle}**\n\n" if ptitle else "") + _md_table(spec.get("cols", []), spec.get("rows", []), 15))
                infos.append(f"{t}: {info}")
            except Exception as e:
                html_parts.append(f'<section class="panel full"><p class="err">{_esc(ptitle or t)}: {_esc(e)}</p></section>')
                infos.append(f"{t} panel FAILED ({e})")
        if self._text_only(__metadata__):
            return self._as_text(title, "\n\n".join(md), note)
        css = (
            "<style>.dash{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}"
            ".panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 12px 8px;min-width:0}"
            ".panel.full{grid-column:1/-1}.panel h3{font-size:13px;font-weight:600;margin:2px 0 8px}.panel .kpi{background:var(--bg)}"
            ".panel.txt p{margin:0;line-height:1.55}.panel .note{margin-top:4px}"
            "@media (max-width:640px){.dash{grid-template-columns:1fr}}" + CARD_CSS + "</style>" + TIMELINE_CSS
        )
        js = (f"<script>{CHART_JS if has_chart else ''}var P=[];{''.join(scripts)}"
              "VT_TOOLBAR({layout:function(st){P.forEach(function(c){c[0].resize(st.fs||st.big?Math.round(c[1]*1.45):c[1])})},"
              "downloads:[['HTML page',VT_HTML]]});</script>")
        head_html = (self._plotly_head() if has_chart else "") + css
        await self._status(__event_emitter__, "Dashboard ready", True)
        page = _page(title, f'<div class="dash">{"".join(html_parts)}</div>{js}', await self._theme(__event_call__, __user__), head_html, note)
        return _embed(page, f"Dashboard '{title}' with {len(items)} panels ({'; '.join(infos)}) was rendered." + AFTER)

    # ------------------------------------------------------------ diagram

    async def diagram(self, mermaid: str, title: str = "", note: str = "", __event_emitter__: Emitter = None, __event_call__: Optional[Callable] = None, __user__: Optional[dict] = None, __metadata__: Optional[dict] = None):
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
        if self._text_only(__metadata__):
            return self._as_text(title or "Diagram", f"```mermaid\n{src}\n```", note)
        body = (
            '<div id="d" style="overflow:auto;text-align:center"></div><div id="e"></div>'
            f'<script type="module">import mermaid from {_js(self.valves.mermaid_url)};var SRC={_js(src)};{DIAGRAM_JS}</script>'
        )
        await self._status(__event_emitter__, "Diagram ready", True)
        first = src.splitlines()[0].strip()
        ctx = f"Diagram '{title or first}' ({first}) was rendered. If the user reports a syntax error, call diagram again with corrected Mermaid." + AFTER
        return _embed(_page(title, body, await self._theme(__event_call__, __user__), "", note), ctx)

    # ------------------------------------------------------------ table

    async def table(self, title: str, columns: str, rows: str, note: str = "", best: str = "", __event_emitter__: Emitter = None, __event_call__: Optional[Callable] = None, __user__: Optional[dict] = None, __metadata__: Optional[dict] = None):
        """
        Show a clean, sortable table in the chat (click a header to sort). Use it for specs, comparisons of products/options/plans, feature matrices, schedules or any data with several attributes per item.
        :param title: Short title in the user's language.
        :param columns: JSON list of column names, e.g. ["Model", "Price (EUR)", "Battery (h)", "5G"].
        :param rows: JSON list of rows, each a list in column order, e.g. [["A1", 499, 12, true], ["B2", 649, 15, false]]. Use plain numbers for numeric cells and true/false for yes/no features (shown as a green check / red cross).
        :param note: Optional source or caveat.
        :param best: Optional JSON object marking which value wins per column in a comparison, e.g. {"Price (EUR)": "min", "Battery (h)": "max"}; the winning cell is highlighted.
        :return: The table, embedded in the chat.
        """
        try:
            cols, body_rows = _table_data(columns, rows)
            best_map = _load(best, "best") if best else {}
        except Exception as e:
            return f"Error: {e}. Pass columns and rows as JSON lists."
        if not isinstance(best_map, dict):
            best_map = {}
        if self._text_only(__metadata__):
            return self._as_text(title, _md_table(cols, body_rows), note)
        opts = {"best": best_map, "firstBold": bool(best_map) or any(isinstance(v, bool) for r in body_rows for v in r)}
        body = (f'<div id="t"></div><script>var TC={_js(cols)},TR={_js(body_rows)};VT_TABLE(document.getElementById("t"),TC,TR,{_js(opts)});'
                'VT_TOOLBAR({downloads:[["CSV data",function(){VT_CSV(TC,TR)}],["HTML page",VT_HTML]]})</script>')
        await self._status(__event_emitter__, "Table ready", True)
        ctx = f"Table '{title}' ({len(body_rows)} rows x {len(cols)} columns, sortable{', best values highlighted' if best_map else ''}) was rendered." + AFTER
        return _embed(_page(title, body, await self._theme(__event_call__, __user__), "", note), ctx)

    # ------------------------------------------------------------ stats

    async def stats(self, title: str, items: str, note: str = "", __event_emitter__: Emitter = None, __event_call__: Optional[Callable] = None, __user__: Optional[dict] = None, __metadata__: Optional[dict] = None):
        """
        Show headline numbers as KPI cards (big value, label, optional change), gauges or progress bars. Use it when the answer is a few key figures rather than a trend: prices, totals, scores, completion, targets.
        :param title: Short title in the user's language.
        :param items: JSON list of cards, 1-12 items: [{"label": "Price", "value": "3,783 $", "change": "-32%", "hint": "since Jan high"}]. "change" is optional; a leading + shows green, - shows red; set "good": false when an increase is bad (e.g. costs). Add "max" (and optional "min", "progress") to draw a gauge, e.g. {"label": "Score", "value": 72, "max": 100}; add "style": "bar" for a progress bar instead; "tone": "up"/"down"/"warn" colours it.
        :param note: Optional source or caveat.
        :return: The cards, embedded in the chat.
        """
        try:
            grid, plain = _cards(items)
        except Exception as e:
            return f"Error: {e}. Pass items as a JSON list of {{label, value, change, hint, max}}."
        if self._text_only(__metadata__):
            return self._as_text(title, _cards_md(plain), note)
        await self._status(__event_emitter__, "Cards ready", True)
        ctx = f"{len(plain)} KPI cards '{title}' were rendered." + AFTER
        body = grid + '<script>VT_TOOLBAR({layout:false,downloads:[["HTML page",VT_HTML]]})</script>'
        return _embed(_page(title, body, await self._theme(__event_call__, __user__), f"<style>{CARD_CSS}</style>", note), ctx)

    # ------------------------------------------------------------ canvas

    async def canvas(self, title: str, content: str, note: str = "", __event_emitter__: Emitter = None, __event_call__: Optional[Callable] = None, __user__: Optional[dict] = None, __metadata__: Optional[dict] = None):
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
function VT_CHART(S){
var D=window.VT_DARK,P=S.palette[D?'dark':'light'],cs=getComputedStyle(document.documentElement);
var C=function(n){return cs.getPropertyValue(n).trim()};
var txt=C('--text'),mut=C('--muted'),grid=C('--grid'),bg=C(S.bgVar||'--bg'),up=C('--up'),down=C('--down'),acc=C('--accent');
var K=S.kind,multi=S.series.length>1,horiz=K==='hbar';
var CART={line:1,area:1,bar:1,hbar:1,stacked:1,scatter:1};
var fmt=function(v){return v==null?'':Math.abs(v)>=1000?v.toLocaleString(undefined,{maximumFractionDigits:0}):v.toLocaleString(undefined,{maximumFractionDigits:2})};
var rgba=function(h,a){if(h.indexOf('rgb')===0)return h.replace(/rgba?\(([^)]+)\)/,function(_,v){return 'rgba('+v.split(',').slice(0,3).join(',')+','+a+')'});
  h=h.replace('#','');return 'rgba('+parseInt(h.substr(0,2),16)+','+parseInt(h.substr(2,2),16)+','+parseInt(h.substr(4,2),16)+','+a+')'};
var esc=function(t){return String(t).replace(/&/g,'&amp;').replace(/</g,'&lt;')};
var xh=S.xKind==='date'?'%{x|%d %b %Y}':'%{x}';
var gd=document.getElementById(S.cid||'c');
var traces=[];
var ax=function(extra){return Object.assign({gridcolor:grid,zerolinecolor:grid,linecolor:grid,tickfont:{color:mut,size:11},title:{font:{color:mut,size:12}},automargin:true},extra||{})};
var L={paper_bgcolor:bg,plot_bgcolor:bg,font:{color:txt,family:'system-ui,-apple-system,Segoe UI,Roboto,sans-serif',size:12},colorway:P,
  margin:{l:8,r:12,t:multi&&CART[K]&&!S.bands.length?36:(S.bands.length?24:10),b:8},showlegend:false,
  legend:{orientation:'h',x:0,y:1.02,yanchor:'bottom',traceorder:'normal',font:{color:txt,size:12},bgcolor:'rgba(0,0,0,0)'},
  hoverlabel:{bgcolor:D?'#262626':'#ffffff',bordercolor:grid,font:{color:txt}},hovermode:'closest',bargap:.28,bargroupgap:.08};
var seq=D?[[0,'#0e3d7e'],[0.5,'#257de0'],[1,'#9dc8f7']]:[[0,'#cce3fd'],[0.5,'#519ced'],[1,'#0f4a96']];
var withMarkers=false,timeAxis=false;

if(K==='donut'){
  var s=S.series[0],pairs=s.x.map(function(x,i){return [x,s.y[i]]}).sort(function(a,b){return b[1]-a[1]});
  if(pairs.length>8){var rest=pairs.slice(7).reduce(function(a,p){return a+(p[1]||0)},0);pairs=pairs.slice(0,7).concat([[S.other||'Other',rest]])}
  traces.push({type:'pie',hole:.56,labels:pairs.map(function(p){return p[0]}),values:pairs.map(function(p){return p[1]}),sort:false,direction:'clockwise',
    marker:{colors:P,line:{color:bg,width:2}},textinfo:'percent',textposition:'outside',outsidetextfont:{color:txt,size:12},
    hovertemplate:'%{label}: %{value:,} (%{percent})<extra></extra>'});
  L.showlegend=true;L.legend={orientation:'h',y:-0.08,font:{color:txt}};L.margin={l:10,r:10,t:30,b:10};
}else if(K==='treemap'||K==='sunburst'){
  traces.push({type:K,labels:S.tree.labels,parents:S.tree.parents,values:S.tree.values,ids:S.tree.ids,branchvalues:S.tree.branch,
    marker:{line:{color:bg,width:2}},textinfo:K==='treemap'?'label+value+percent parent':'label+percent parent',
    insidetextfont:{size:13,color:'#ffffff'},outsidetextfont:{color:txt},hovertemplate:'<b>%{label}</b><br>%{value:,}<br>%{percentParent:.1%}<extra></extra>',
    root:{color:bg},pathbar:{visible:K==='treemap',textfont:{color:txt}},tiling:{pad:2}});
  L.margin={l:4,r:4,t:K==='treemap'?24:8,b:4};
}else if(K==='funnel'){
  var f0=S.series[0];
  traces.push({type:'funnel',y:f0.x,x:f0.y,textinfo:'value+percent initial',texttemplate:'%{value:,}  ·  %{percentInitial:.0%}',
    textfont:{color:'#ffffff',size:12},marker:{color:f0.y.map(function(_,i){return rgba(P[0],1-Math.min(.55,i*.09))}),line:{color:bg,width:1}},
    connector:{fillcolor:rgba(P[0],.18),line:{width:0}},hovertemplate:'%{y}: %{x:,} (%{percentInitial:.1%} of first, %{percentPrevious:.1%} of previous)<extra></extra>'});
  L.yaxis=ax({type:'category',gridcolor:'rgba(0,0,0,0)'});L.xaxis=ax({visible:false});L.margin.l=8;
}else if(K==='waterfall'){
  var w0=S.series[0];
  traces.push({type:'waterfall',x:w0.x,y:w0.y,measure:S.measure,orientation:'v',text:w0.y.map(function(v,i){return (S.measure[i]==='total'?'':v>0?'+':'')+fmt(v)}),
    textposition:'outside',cliponaxis:false,textfont:{color:txt,size:11},connector:{line:{color:mut,width:1,dash:'dot'}},
    increasing:{marker:{color:up}},decreasing:{marker:{color:down}},totals:{marker:{color:acc}},hovertemplate:'%{x}: %{y:,}<extra></extra>'});
  L.xaxis=ax({type:'category',title:{text:S.xLabel},showgrid:false});L.yaxis=ax({title:{text:S.yLabel},zerolinecolor:mut});L.margin.t=20;
}else if(K==='radar'){
  S.series.forEach(function(s,i){var c=P[i%P.length];
    traces.push({type:'scatterpolar',name:s.name||'',r:s.y.concat([s.y[0]]),theta:s.x.concat([s.x[0]]),fill:'toself',fillcolor:rgba(c,.16),
      line:{color:c,width:2},marker:{size:6,color:c},hovertemplate:(multi?'<b>'+esc(s.name||'')+'</b> ':'')+'%{theta}: %{r:,}<extra></extra>'})});
  L.polar={bgcolor:bg,radialaxis:{gridcolor:grid,linecolor:grid,tickfont:{color:mut,size:10},angle:90,showline:false},angularaxis:{gridcolor:grid,linecolor:grid,tickfont:{color:txt,size:12}}};
  L.showlegend=multi;L.legend.y=-0.1;L.legend.yanchor='top';L.margin={l:40,r:40,t:24,b:multi?40:24};
}else if(K==='heatmap'){
  var H=S.heat,zs=[].concat.apply([],H.z).filter(function(v){return v!=null}),zmin=Math.min.apply(null,zs),zmax=Math.max.apply(null,zs),div=zmin<0&&zmax>0;
  var lim=Math.max(Math.abs(zmin),Math.abs(zmax));
  traces.push({type:'heatmap',x:H.x,y:H.y,z:H.z,xgap:2,ygap:2,hoverongaps:false,
    colorscale:div?[[0,down],[0.5,D?'#383838':'#efefef'],[1,acc]]:seq,zmin:div?-lim:zmin,zmax:div?lim:zmax,
    texttemplate:H.x.length*H.y.length<=400&&((gd.clientWidth||600)-110)/H.x.length>=36?'%{z:,.4~g}':'',textfont:{size:11},
    colorbar:{thickness:10,outlinewidth:0,tickfont:{color:mut,size:10},title:{text:S.zLabel||'',font:{color:mut,size:11}}},
    hovertemplate:'%{y} · %{x}: %{z:,}<extra></extra>'});
  L.xaxis=ax({type:'category',showgrid:false,side:'bottom',title:{text:S.xLabel}});L.yaxis=ax({type:'category',autorange:'reversed',showgrid:false,title:{text:S.yLabel}});
}else if(K==='sankey'){
  var N=S.sankey,nc=N.nodes.map(function(_,i){return i<P.length?P[i]:mut});
  traces.push({type:'sankey',arrangement:'snap',valueformat:',.4~g',
    node:{label:N.nodes,color:nc,pad:16,thickness:16,line:{color:bg,width:1},hovertemplate:'%{label}: %{value:,}<extra></extra>'},
    link:{source:N.src,target:N.dst,value:N.val,color:N.src.map(function(i){return rgba(nc[i],.32)}),hovertemplate:'%{source.label} → %{target.label}: %{value:,}<extra></extra>'},
    textfont:{color:txt,size:12}});
  L.margin={l:8,r:8,t:12,b:8};
}else if(K==='candle'){
  var CD=S.candle;withMarkers=true;timeAxis=true;
  traces.push({type:'candlestick',x:CD.x,open:CD.o,high:CD.h,low:CD.l,close:CD.c,name:'',increasing:{line:{color:up,width:1},fillcolor:up},
    decreasing:{line:{color:down,width:1},fillcolor:down},whiskerwidth:.4,hoverinfo:'x+text',
    text:CD.x.map(function(_,i){return 'O '+fmt(CD.o[i])+'  H '+fmt(CD.h[i])+'  L '+fmt(CD.l[i])+'  C '+fmt(CD.c[i])})});
  L.xaxis=ax({type:'date',rangeslider:{visible:false},showgrid:false,title:{text:S.xLabel}});
  L.yaxis=ax({title:{text:S.yLabel},type:S.log?'log':'linear',domain:CD.v?[0.26,1]:[0,1]});
  if(CD.v){traces.push({type:'bar',x:CD.x,y:CD.v,yaxis:'y2',marker:{color:CD.c.map(function(c,i){return rgba(c>=CD.o[i]?up:down,.45)})},hovertemplate:'%{x|%d %b %Y}: %{y:,}<extra></extra>'});
    L.yaxis2=ax({domain:[0,0.2],showgrid:false,tickfont:{color:mut,size:9},title:{text:S.volLabel||''}})}
}else if(K==='gantt'){
  var G=S.gantt;timeAxis=true;
  var groups=[];G.tasks.forEach(function(t){if(groups.indexOf(t.group)<0)groups.push(t.group)});
  groups.forEach(function(g,gi){var ts=G.tasks.filter(function(t){return t.group===g});
    traces.push({type:'bar',orientation:'h',name:g||'',y:ts.map(function(t){return t.name}),base:ts.map(function(t){return t.start}),
      x:ts.map(function(t){return Date.parse(t.end)-Date.parse(t.start)}),marker:{color:P[gi%P.length],cornerradius:4,line:{color:bg,width:1}},
      customdata:ts.map(function(t){return [t.start,t.end]}),hovertemplate:'<b>%{y}</b><br>%{customdata[0]} → %{customdata[1]}<extra></extra>'})});
  L.barmode='overlay';L.bargap=.35;L.showlegend=groups.length>1&&!!groups[0];L.legend.y=-0.08;L.legend.yanchor='top';
  L.xaxis=ax({type:'date',showgrid:true,title:{text:S.xLabel}});
  L.yaxis=ax({type:'category',autorange:'reversed',showgrid:false,categoryorder:'array',categoryarray:G.tasks.map(function(t){return t.name})});
  L.shapes=(G.milestones||[]).map(function(m){return {type:'line',xref:'x',yref:'paper',x0:m.date,x1:m.date,y0:0,y1:1,line:{color:mut,width:1,dash:'dot'}}});
}else{
  /* cartesian: line, area, bar, hbar, stacked, scatter */
  withMarkers=!horiz&&K!=='stacked';timeAxis=true;
  S.series.forEach(function(s,i){
    var c=P[i%P.length],t={name:s.name||'',x:horiz?s.y:s.x,y:horiz?s.x:s.y,
      hovertemplate:(multi?'<b>'+esc(s.name||'')+'</b> ':'')+(horiz?'%{y}: %{x:,}':((K==='line'||K==='area')&&multi?'':(S.xKind==='date'?xh:'%{x}')+': ')+'%{y:,}')+'<extra></extra>'};
    if(K==='line'||K==='area'){t.type='scatter';t.mode=s.x.length<=40?'lines+markers':'lines';t.line={color:c,width:2.2,shape:'linear'};t.marker={size:6,color:c,line:{color:bg,width:1.5}};t.connectgaps=true;
      if(K==='area'){t.fill=multi?'tonexty':'tozeroy';t.fillcolor=rgba(c,multi?.25:.2);if(multi)t.stackgroup='a'}}
    else if(K==='scatter'){t.type='scatter';t.mode='markers';t.marker={size:9,color:c,opacity:.85,line:{color:bg,width:1.5}}}
    else{t.type='bar';t.orientation=horiz?'h':'v';t.marker={color:c,line:{color:bg,width:1},cornerradius:4};
      var mixed=!multi&&s.y.some(function(v){return v<0})&&s.y.some(function(v){return v>0});
      if(mixed)t.marker.color=s.y.map(function(v){return v<0?down:up});
      if(!multi&&s.x.length<=30){var pct=/%/.test((S.yLabel||'')+' '+(S.xLabel||''));t.text=s.y.map(function(v){return v==null?'':(v>0&&mixed?'+':'')+fmt(v)+(pct?'%':'')});
        t.textposition='outside';t.cliponaxis=false;t.textfont={color:txt,size:11};
        var vv=s.y.filter(function(v){return v!=null}),lo=Math.min(0,Math.min.apply(null,vv)),hi=Math.max(0,Math.max.apply(null,vv)),pd=(hi-lo)*0.16||1;
        S.valRange=[lo<0?lo-pd:0,hi>0?hi+pd:0]}}
    traces.push(t);
  });
  L.uniformtext={mode:'hide',minsize:10};  /* value labels that would have to shrink are hidden, never crammed */
  L.showlegend=multi;L.hovermode=(K==='line'||K==='area')&&multi?'x unified':'closest';L.barmode=K==='stacked'?'stack':'group';
  if(multi&&S.bands.length){L.legend.y=-0.12;L.legend.yanchor='top';L.margin.t=24}
  if(horiz){L.xaxis=ax({title:{text:S.yLabel||S.xLabel},range:S.valRange,zerolinecolor:mut});L.yaxis=ax({autorange:'reversed',type:'category',gridcolor:'rgba(0,0,0,0)'})}
  else{
    L.xaxis=ax({type:S.xKind==='date'?'date':S.xKind==='linear'?'linear':'category',title:{text:S.xLabel},showgrid:false,
      nticks:Math.max(4,Math.floor((window.innerWidth||600)/(S.xKind==='category'?64:80)))});
    L.yaxis=ax({title:{text:S.yLabel},type:S.log?'log':'linear',tickformat:S.log?',.0f':undefined,dtick:S.log?'D2':undefined,rangemode:S.log?undefined:(K==='bar'||K==='stacked'||K==='area'?'tozero':'normal'),range:K==='bar'?S.valRange:undefined,zerolinecolor:K==='bar'?mut:grid});
  }
}
/* Category axes never rotate or overlap their labels: measure them, shorten the longest (full text stays in the
   hover) and show every k-th one so they always fit side by side, whatever the width or the number of labels. */
var _mc=document.createElement('canvas').getContext('2d');
var _tw=function(t){_mc.font='400 11px system-ui,-apple-system,Segoe UI,Roboto,sans-serif';return _mc.measureText(String(t)).width};
var _cut=function(t,mx){t=String(t);if(_tw(t)<=mx)return t;while(t.length>1&&_tw(t+'…')>mx)t=t.slice(0,-1);return t.trim()+'…'};
var _W=(gd.clientWidth||window.innerWidth||600);
var _wrap=function(t,mx){t=String(t);if(_tw(t)<=mx)return t;var w=t.split(' '),a='';
  while(w.length&&_tw((a?a+' ':'')+w[0])<=mx)a=(a?a+' ':'')+w.shift();if(!a)return _cut(t,mx);return a+'<br>'+_cut(w.join(' '),mx)};
var fitCat=function(axis,labels,horizontal){if(!axis||!labels||!labels.length)return;labels=labels.filter(function(v,i,a){return a.indexOf(v)===i});
  if(horizontal){var mx=Math.max(70,_W*0.38);axis.tickmode='array';axis.tickvals=labels;axis.ticktext=labels.map(function(l){return _wrap(l,mx)});return}
  var avail=Math.max(120,_W-90),full=Math.max.apply(null,labels.map(_tw)),mx2=Math.min(avail*0.45,full>avail/labels.length-14?Math.max(full*0.55,40):full),
    k=Math.max(1,Math.ceil(labels.length*(mx2+14)/avail));
  var vals=labels.filter(function(_,i){return i%k===0});
  axis.tickmode='array';axis.tickvals=vals;axis.ticktext=vals.map(function(l){return _wrap(l,mx2)});axis.tickangle=0;axis.nticks=undefined};
if(K==='heatmap'&&S.heat){fitCat(L.xaxis,S.heat.x.map(String),false);fitCat(L.yaxis,S.heat.y.map(String),true)}
else if(CART[K]&&L.xaxis){
  var _cats=[].concat.apply([],S.series.map(function(s){return s.x.map(String)}));
  if(horiz)fitCat(L.yaxis,_cats,true);else if(S.xKind==='category')fitCat(L.xaxis,_cats,false);
}
if(timeAxis&&!horiz&&L.yaxis){
  L.shapes=(L.shapes||[]).concat(S.bands.map(function(b,_bi){return {type:'rect',xref:'x',yref:'paper',x0:b.start,x1:b.end,y0:0,y1:1,line:{width:0},layer:'below',
    fillcolor:b.tone==='up'?rgba(up,D?.13:.10):b.tone==='down'?rgba(down,D?.13:.10):rgba(mut,_bi%2?.045:.12)}}));
  if(withMarkers&&S.markers.length&&S.series.length===1){var vs=S.series[0].y.concat(S.markers.map(function(m){return m.y})).filter(function(v){return v!=null&&(!S.log||v>0)});
    if(K==='candle')vs=vs.concat(S.candle.h,S.candle.l);
    var f=S.log?function(v){return Math.log10(v)}:function(v){return v},lo=Math.min.apply(null,vs.map(f)),hi=Math.max.apply(null,vs.map(f)),sp=(hi-lo)||1;
    L.yaxis.range=[lo-sp*0.06,hi+sp*0.24];if(!S.log&&lo>=0&&K==='area')L.yaxis.range[0]=0;L.yaxis.autorange=false}
  if(withMarkers&&S.markers.length){traces.push({type:'scatter',mode:'markers',x:S.markers.map(function(m){return m.x}),y:S.markers.map(function(m){return m.y}),
    text:S.markers.map(function(m){return m.label}),showlegend:false,hovertemplate:'%{text}: %{y:,}<extra></extra>',marker:{size:9,color:txt,line:{color:bg,width:2}}})}
}
/* Collision-free labels: measure every label in pixels after Plotly has laid out the axes, then
   (1) stack phase/milestone labels in rows above the plot so none overlap, and
   (2) give every marker label the free spot (above/below, nudged sideways) that hits nothing. */
var mctx=document.createElement('canvas').getContext('2d');
var tw=function(t,b){mctx.font=(b?'700 ':'400 ')+'11px system-ui,-apple-system,Segoe UI,Roboto,sans-serif';return mctx.measureText(String(t)).width};
var busy=false,again=false;
var tops=S.bands.slice();if(K==='gantt')tops=(S.gantt.milestones||[]).map(function(m){return {start:m.date,end:m.date,label:m.label,tone:'neutral'}});
function arrange(){
  if(!timeAxis||horiz||(!tops.length&&!(withMarkers&&S.markers.length)))return Promise.resolve();
  if(busy){again=true;return Promise.resolve()}busy=true;
  var fl=gd._fullLayout,xa=fl.xaxis,X0=xa._offset,X1=xa._offset+xa._length;
  var px=function(x){return xa.l2p(xa.d2l(x))+X0};
  var rows=[],band=[],keyed=false;
  var place=function(useNum){rows=[];band=[];var n=0;
  tops.forEach(function(b){if(!b.label)return;n++;var a=Math.max(px(b.start),X0),z=Math.min(px(b.end),X1);if(z<a||a>X1||z<X0)return;
    var shown=useNum?String(n):b.label;
    var w=tw(shown,true)+10,c=Math.min(Math.max((a+z)/2,X0+w/2),X1-w/2),l=c-w/2,r=c+w/2,row=0;
    while(rows[row]&&rows[row].some(function(iv){return l<iv[1]&&r>iv[0]}))row++;
    (rows[row]=rows[row]||[]).push([l,r]);
    band.push({xref:'paper',yref:'paper',x:(c-X0)/(X1-X0),y:1,xanchor:'center',yanchor:'bottom',yshift:2+row*15,showarrow:false,
      text:'<b>'+esc(shown)+'</b>',font:{size:11,color:b.tone==='up'?up:b.tone==='down'?down:mut}})})};
  place(false);
  if(rows.length>2){place(true);keyed=rows.length<=2;if(!keyed){band=[];rows=[]}}
  /* labels that do not fit in two rows: numbered tags on the chart and a readable key under it */
  var key=document.getElementById((S.cid||'c')+'-key');
  if(!key){key=document.createElement('div');key.id=(S.cid||'c')+'-key';key.className='bkey';gd.parentNode.insertBefore(key,gd.nextSibling)}
  var fx=function(v){var n=+v;return S.xKind==='linear'&&isFinite(n)?String(Math.round(n)):String(v).slice(0,10)};
  key.innerHTML=(rows.length>2||keyed||(!band.length&&tops.some(function(b){return b.label})))?tops.filter(function(b){return b.label}).map(function(b,i){
    var col=b.tone==='up'?up:b.tone==='down'?down:mut;return '<span><b style="color:'+col+'">'+(i+1)+'</b> '+esc(b.label)+' <i>'+esc(fx(b.start))+'–'+esc(fx(b.end))+'</i></span>'}).join(''):'';
  var mt=L.showlegend&&L.legend.yanchor==='bottom'&&!tops.length?36:Math.max(10,rows.length*15+8);
  return Plotly.relayout(gd,{'margin.t':mt,annotations:band}).then(function(){
    if(!(withMarkers&&S.markers.length))return;
    fl=gd._fullLayout;xa=fl.xaxis;var ya=fl.yaxis,Y0=ya._offset,Y1=ya._offset+ya._length;X0=xa._offset;X1=xa._offset+xa._length;
    var py=function(y){return ya.l2p(ya.d2l(y))+Y0};
    var pts=[];S.series.forEach(function(s){var prev=null;s.x.forEach(function(x,i){if(s.y[i]==null)return;var q=[px(x),py(s.y[i])];
      if(prev)for(var k=1;k<8;k++)pts.push([prev[0]+(q[0]-prev[0])*k/8,prev[1]+(q[1]-prev[1])*k/8]);pts.push(q);prev=q})});
    if(K==='candle')S.candle.x.forEach(function(x,i){var X=px(x);pts.push([X,py(S.candle.h[i])],[X,py(S.candle.l[i])])});
    var dots=S.markers.map(function(m){return [px(m.x),py(m.y)]});
    var boxes=[],out=[],mkey=[];
    var segs=[],cross=function(a,b,bx){var n=12;for(var k=1;k<n;k++){var x=a[0]+(b[0]-a[0])*k/n,y=a[1]+(b[1]-a[1])*k/n;if(x>bx[0]&&x<bx[2]&&y>bx[1]&&y<bx[3])return true}return false};
    /* markers on (almost) the same spot share one label instead of fighting for space with crossing leaders */
    var ms=[];S.markers.map(function(m,i){return {m:m,X:dots[i][0],Y:dots[i][1],labels:[String(m.label)]}}).sort(function(a,b){return a.X-b.X})
      .forEach(function(c){var p=ms[ms.length-1];if(p&&Math.abs(c.X-p.X)<18&&Math.abs(c.Y-p.Y)<26)p.labels.push(c.labels[0]);else ms.push(c)});
    dots=ms.map(function(c){return [c.X,c.Y]});
    ms.forEach(function(c,i){var m=c.m,X=c.X,Y=c.Y;if(!(X>=X0-1&&X<=X1+1))return;
      var lab=c.labels.length<=2?c.labels.join(' · '):c.labels[0]+' · '+c.labels[1]+' (+'+(c.labels.length-2)+')',lines=[lab];
      if(tw(lab)+10>Math.max(120,(X1-X0)*0.3)){var cut=lab.lastIndexOf(' (');if(cut<4){var h=Math.floor(lab.length/2);cut=lab.lastIndexOf(' ',h);if(cut<4)cut=lab.indexOf(' ',h)}
        if(cut>3)lines=[lab.slice(0,cut).trim(),lab.slice(cut).trim()]}
      var best=null,w,H,tagged=false;
      var tryPlace=function(){w=Math.max.apply(null,lines.map(function(t){return tw(t)}))+10;H=lines.length*15+4;best=null;
      [-22,22,-40,40,-60,60,-82,82,-110,110,-140,140,-175,175].forEach(function(dy){[0,-0.5,0.5,-1,1,-1.6,1.6,-2.4,2.4].forEach(function(f){
        var cx=Math.min(Math.max(X+f*(w/2+8),X0+w/2+2),X1-w/2-2),t=dy<0?Y+dy-H:Y+dy,b=t+H,l=cx-w/2,r=cx+w/2,pen=Math.abs(dy)+Math.abs(cx-X)*0.6;
        if(t<Y0+2||b>Y1-2)pen+=5000;
        boxes.forEach(function(o){var ox=Math.min(r,o[2])-Math.max(l,o[0]),oy=Math.min(b,o[3])-Math.max(t,o[1]);if(ox>-4&&oy>-3)pen+=3000+ox*oy});
        dots.forEach(function(d,j){if(d[0]>l-6&&d[0]<r+6&&d[1]>t-6&&d[1]<b+6)pen+=j===i?4000:1500});
        pts.forEach(function(q){if(q[0]>l-2&&q[0]<r+2&&q[1]>t-2&&q[1]<b+2)pen+=60});
        var tail=[cx,dy<0?b:t];boxes.forEach(function(o){if(cross([X,Y],tail,o))pen+=2500});
        segs.forEach(function(sg){if(cross(sg[0],sg[1],[l,t,r,b]))pen+=2500});
        if(!best||pen<best.pen)best={pen:pen,dy:dy,cx:cx,box:[l,t,r,b]}})})};
      tryPlace();
      /* no free spot for the full label: a number tag on the chart, the full label in the key under it */
      if(best.pen>=1500){mkey.push(lab);lines=[String(mkey.length)];tagged=true;tryPlace()}
      boxes.push(best.box);segs.push([[X,Y],[best.cx,best.dy<0?best.box[3]:best.box[1]]]);
      out.push({x:m.x,y:ya.type==='log'?Math.log10(m.y):m.y,xref:'x',yref:'y',text:lines.map(esc).join('<br>'),showarrow:true,arrowhead:0,arrowwidth:1,arrowcolor:mut,
        ax:best.cx-X,ay:best.dy,xanchor:'center',yanchor:best.dy<0?'bottom':'top',font:{size:11,color:txt},
        bgcolor:D?'rgba(23,23,23,.88)':'rgba(255,255,255,.9)',borderpad:2})});
    var mk=document.getElementById((S.cid||'c')+'-mkey');
    if(!mk){mk=document.createElement('div');mk.id=(S.cid||'c')+'-mkey';mk.className='bkey';gd.parentNode.insertBefore(mk,(document.getElementById((S.cid||'c')+'-key')||gd).nextSibling)}
    mk.innerHTML=mkey.map(function(t,i){return '<span><b>'+(i+1)+'</b> '+esc(t)+'</span>'}).join('');
    return Plotly.relayout(gd,{annotations:band.concat(out)});
  }).then(function(){busy=false;VT_POST();if(again){again=false;return arrange()}},function(){busy=false});
}
var rt=null;addEventListener('resize',function(){clearTimeout(rt);rt=setTimeout(arrange,180)});
Plotly.newPlot(gd,traces,L,{responsive:true,displayModeBar:false}).then(arrange).then(VT_POST);
var cols=S.cols||[],rows=S.rows||[];
if(S.table&&S.tid&&rows.length){
  var det=document.createElement('details'),sum=document.createElement('summary');sum.textContent='☰ '+rows.length+' × '+cols.length;det.appendChild(sum);
  document.getElementById(S.tid).appendChild(det);VT_TABLE(det,cols,rows);
}
var img=function(fmt){var r=gd.getBoundingClientRect();Plotly.toImage(gd,{format:fmt,width:Math.round(r.width),height:Math.round(r.height),scale:fmt==='png'?2:1})
  .then(function(u){return fetch(u)}).then(function(r){return r.blob()}).then(function(b){VT_SAVE(b,fmt)})};
var api={gd:gd,arrange:arrange,img:img,cols:cols,rows:rows,
  resize:function(h){gd.style.height=h+'px';return Plotly.Plots.resize(gd).then(arrange)}};
if(!S.panel)VT_TOOLBAR({layout:function(st){api.resize(st.fs?Math.max(S.height,innerHeight-160):st.big?Math.round(S.height*1.75):S.height)},
  downloads:[['PNG image',function(){img('png')}],['SVG image',function(){img('svg')}]].concat(rows.length?[['CSV data',function(){VT_CSV(cols,rows)}]]:[])});
return api;
}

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
