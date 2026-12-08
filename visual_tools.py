"""
title: Visual Tools
author: kroryan
author_url: https://github.com/kroryan/visualmode-openwebui
funding_url: https://github.com/kroryan/visualmode-openwebui
icon_url: https://raw.githubusercontent.com/kroryan/visualmode-openwebui/main/docs/icon.png
description: Interactive visuals rendered right inside the chat -- Plotly charts (line, area, bar, stacked, scatter, donut, with phase bands and annotated pivots), Mermaid diagrams, sortable tables, KPI cards and free SVG/HTML canvases. The model only supplies the data; the tool guarantees a clean, readable, colour-blind-safe render in light or dark mode.
version: 1.1.0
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
    title_html = f"<h2>{_esc(title)}</h2>" if title else ""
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
        body = f'<div id="t"></div><script>VT_TABLE(document.getElementById("t"),{_js(cols)},{_js(body_rows)})</script>'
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
            ".kc{font-size:13px;font-weight:600}.kh{color:var(--muted);font-size:12px;margin-top:2px}</style>"
        )
        await self._status(__event_emitter__, "Cards ready", True)
        ctx = f"{len(cards)} KPI cards '{title}' were rendered." + AFTER
        return _embed(_page(title, f'<div class="kgrid">{"".join(cards)}</div>', await self._theme(__event_call__, __user__), css, note), ctx)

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
            page = _page(title, f'<div class="cv">{src}</div>', await self._theme(__event_call__, __user__), css, note)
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
      if(!multi&&s.x.length<=24){t.text=s.y.map(fmt);t.textposition='outside';t.cliponaxis=false;t.textfont={color:txt,size:11}}}
    traces.push(t);
  });
}
var ax=function(extra){return Object.assign({gridcolor:grid,zerolinecolor:grid,linecolor:grid,tickfont:{color:mut,size:11},title:{font:{color:mut,size:12}},automargin:true},extra||{})};
var L={paper_bgcolor:bg,plot_bgcolor:bg,font:{color:txt,family:'system-ui,-apple-system,Segoe UI,Roboto,sans-serif',size:12},
  margin:{l:8,r:12,t:multi&&K!=='donut'?36:(S.bands.length?24:10),b:8},showlegend:multi||K==='donut',
  legend:{orientation:'h',x:0,y:1.02,yanchor:'bottom',traceorder:'normal',font:{color:txt,size:12},bgcolor:'rgba(0,0,0,0)'},
  hoverlabel:{bgcolor:D?'#262626':'#ffffff',bordercolor:grid,font:{color:txt}},hovermode:(K==='line'||K==='area')&&multi?'x unified':'closest',
  bargap:.28,bargroupgap:.08,barmode:K==='stacked'?'stack':'group'};
if(multi&&S.bands.length&&K!=='donut'){L.legend.y=-0.12;L.legend.yanchor='top';L.margin.t=24}
if(K==='donut'){L.legend={orientation:'h',y:-0.08,font:{color:txt}};L.margin={l:10,r:10,t:30,b:10}}
else if(horiz){L.xaxis=ax({title:{text:S.yLabel}});L.yaxis=ax({autorange:'reversed',type:'category',gridcolor:'rgba(0,0,0,0)'})}
else{
  L.xaxis=ax({type:S.xKind==='date'?'date':S.xKind==='linear'?'linear':'category',title:{text:S.xLabel},showgrid:false});
  L.yaxis=ax({title:{text:S.yLabel},type:S.log?'log':'linear',tickformat:S.log?',.0f':undefined,dtick:S.log?'D2':undefined,rangemode:S.log?undefined:(K==='bar'||K==='stacked'||K==='area'?'tozero':'normal')});
  var up=C('--up'),down=C('--down');
  var rgba=function(h,a){h=h.replace('#','');return 'rgba('+parseInt(h.substr(0,2),16)+','+parseInt(h.substr(2,2),16)+','+parseInt(h.substr(4,2),16)+','+a+')'};
  var mid=function(a,b){if(S.xKind!=='date')return (Number(a)+Number(b))/2;return new Date((Date.parse(a)+Date.parse(b))/2).toISOString().slice(0,10)};
  L.shapes=S.bands.map(function(b){return {type:'rect',xref:'x',yref:'paper',x0:b.start,x1:b.end,y0:0,y1:1,line:{width:0},layer:'below',
    fillcolor:b.tone==='up'?rgba(up,D?.13:.10):b.tone==='down'?rgba(down,D?.13:.10):rgba(mut,.10)}});
  var side=function(m){var s0=S.series[0];if(S.series.length!==1||S.xKind!=='date')return -1;
    var t=Date.parse(m.x),prev=null,next=null;s0.x.forEach(function(x,i){var d=Date.parse(x);if(d<t&&(prev===null||d>prev.t))prev={t:d,y:s0.y[i]};if(d>t&&(next===null||d<next.t))next={t:d,y:s0.y[i]}});
    var lo=(prev&&prev.y>m.y)||(next&&next.y>m.y),hi=(prev&&prev.y<m.y)||(next&&next.y<m.y);return lo&&!hi?1:-1};
  L.annotations=S.bands.filter(function(b){return b.label}).map(function(b){return {x:mid(b.start,b.end),y:1,xref:'x',yref:'paper',yanchor:'bottom',showarrow:false,
    text:'<b>'+String(b.label).replace(/</g,'&lt;')+'</b>',font:{size:11,color:b.tone==='up'?up:b.tone==='down'?down:mut}}}).concat(
    S.markers.map(function(m,i){return {x:m.x,y:S.log?Math.log10(m.y):m.y,text:String(m.label).replace(/</g,'&lt;'),showarrow:true,arrowhead:0,arrowcolor:mut,ax:0,
      ay:side(m)*28,font:{size:11,color:txt},bgcolor:D?'rgba(23,23,23,.85)':'rgba(255,255,255,.85)',borderpad:2}}));
  if(S.markers.length){traces.push({type:'scatter',mode:'markers',x:S.markers.map(function(m){return m.x}),y:S.markers.map(function(m){return m.y}),
    text:S.markers.map(function(m){return m.label}),showlegend:false,hovertemplate:'%{text}: %{y:,}<extra></extra>',marker:{size:9,color:txt,line:{color:bg,width:2}}})}
}
Plotly.newPlot('c',traces,L,{responsive:true,displayModeBar:false}).then(VT_POST);
if(S.table){
  var cols,rows;
  if(S.series.length===1||K==='donut'){var s0=S.series[0];cols=[S.xLabel||'',s0.name||S.yLabel||'Value'];rows=s0.x.map(function(x,i){return [x,s0.y[i]]})}
  else{var keys=[],seen={};S.series.forEach(function(s){s.x.forEach(function(x){if(!seen[x]){seen[x]=1;keys.push(x)}})});
    cols=[S.xLabel||''].concat(S.series.map(function(s){return s.name}));
    rows=keys.map(function(k){return [k].concat(S.series.map(function(s){var i=s.x.indexOf(k);return i<0?null:s.y[i]}))})}
  var det=document.createElement('details'),sum=document.createElement('summary');sum.textContent='☰ '+rows.length+' × '+cols.length;det.appendChild(sum);
  document.getElementById('t').appendChild(det);VT_TABLE(det,cols,rows);
}
})();
"""

DIAGRAM_JS = r"""
var D=window.VT_DARK,cs=getComputedStyle(document.documentElement),C=function(n){return cs.getPropertyValue(n).trim()};
mermaid.initialize({startOnLoad:false,securityLevel:'strict',theme:'base',fontFamily:'system-ui,-apple-system,Segoe UI,Roboto,sans-serif',
  themeVariables:{darkMode:D,background:C('--bg'),primaryColor:D?'#1e3a5f':'#dbeafe',primaryTextColor:C('--text'),primaryBorderColor:C('--accent'),
  secondaryColor:D?'#3b2a1a':'#ffedd5',tertiaryColor:D?'#1f2a24':'#dcfce7',lineColor:C('--muted'),textColor:C('--text'),mainBkg:D?'#1e3a5f':'#dbeafe',
  nodeBorder:C('--accent'),clusterBkg:C('--card'),clusterBorder:C('--line'),edgeLabelBackground:C('--bg'),fontSize:'15px'},
  flowchart:{htmlLabels:true,curve:'basis',padding:12},gantt:{barHeight:22,fontSize:12}});
function fix(s){return s.replace(/\[([^\]"\n]*[()À-ɏ:;,&\/#'][^\]"\n]*)\]/g,function(_,t){return '["'+t.replace(/"/g,"'")+'"]'})}
function clean(){document.querySelectorAll('body > :not(.vt)').forEach(function(n){n.remove()})}
async function draw(s){clean();var r=await mermaid.render('m'+Math.random().toString(36).slice(2),s);document.getElementById('d').innerHTML=r.svg;
  var svg=document.querySelector('#d svg');if(svg){var w=parseFloat(svg.style.maxWidth)||0;svg.style.maxWidth=w?Math.min(w,document.body.clientWidth-28)+'px':'100%';svg.style.width='100%';svg.style.height='auto'}}
try{await draw(SRC)}catch(e1){try{await draw(fix(SRC))}catch(e2){
  document.getElementById('e').innerHTML='<p class="err"></p><pre class="src"></pre>';
  document.querySelector('#e .err').textContent='Mermaid: '+(e1&&e1.message||e1);document.querySelector('#e .src').textContent=SRC}}
clean();VT_POST();
"""
