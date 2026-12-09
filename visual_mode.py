"""
title: Visual Mode
author: kroryan
author_url: https://github.com/kroryan/visualmode-openwebui
description: Makes the model answer with readable visuals in the user's own language. With the Visual Tools tool installed there is ONE switch: tick "Visual Tools" in the chat's + menu and Visual Mode turns on with it (the model only passes data and the charts, diagrams, tables and cards always render cleanly). Without Visual Tools it shows its own "Visual Mode" switch and falls back to tested Plotly / Mermaid / SVG code blocks. When off, it adds nothing.
version: 1.6.0
license: MIT
"""

from pydantic import BaseModel, Field

INSTRUCTIONS = """\
[VISUAL MODE ENABLED BY THE USER]
LANGUAGE: always write your answer -- and every text inside the visuals (titles, labels, axis names, notes, legends) -- in the same language the user writes in. These instructions are in English; that never changes the language of your answer.

In this answer you MUST include at least one visual that genuinely helps understanding. It must be READABLE in a narrow panel (~450 px): few elements, high contrast, short labels, nothing crammed.

TOOLS FIRST: if the tools chart, diagram, table, stats or canvas (Visual Tools) are available to you, CALL THEM instead of writing the blocks below -- pass only the data as JSON and they render a clean interactive visual. After the call, do not repeat the data; just explain it. Only when those tools are not available, write the blocks below.

1) DATA (prices, time series, cycles, comparisons, percentages, rankings) -> a Plotly chart in ONE self-contained ```html block, following this skeleton:
```html
<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<script src="https://cdn.jsdelivr.net/npm/plotly.js-dist-min@2"></script>
<style>html,body{margin:0;background:#0f172a;color:#e2e8f0;font:14px system-ui,sans-serif}.card{padding:12px 14px 4px}h2{font-size:17px;margin:4px 0}.chart{width:100%;height:min(75vh,600px)}.note{color:#94a3b8;font-size:12px;margin:2px 0 14px}</style></head>
<body><div class="card"><h2>SHORT TITLE (unit)</h2><div id="c1" class="chart"></div><p class="note">Source / "approximate data"</p></div>
<script>
const series=[["YYYY-MM-DD",value], ...];              // real ISO dates, sorted
const phases=[["start","end",1,"+120%"], ...];          // 1 = up/positive, 0 = down/negative (optional)
const pivots=[["YYYY-MM-DD",value,"High 2011"], ...];   // key highs/lows (optional, 3-8)
const mid=(a,b)=>new Date((Date.parse(a)+Date.parse(b))/2).toISOString().slice(0,10);
Plotly.newPlot("c1",[
 {x:series.map(p=>p[0]),y:series.map(p=>p[1]),type:"scatter",mode:"lines",line:{color:"#fbbf24",width:2.5},hovertemplate:"%{x|%b %Y}: %{y:,.0f}<extra></extra>"},
 {x:pivots.map(p=>p[0]),y:pivots.map(p=>p[1]),text:pivots.map(p=>p[2]),type:"scatter",mode:"markers",marker:{size:10,color:"#f8fafc",line:{color:"#0f172a",width:2}},hovertemplate:"%{text}: %{y:,.0f}<extra></extra>"}
],{paper_bgcolor:"#0f172a",plot_bgcolor:"#0f172a",font:{color:"#e2e8f0"},margin:{l:56,r:16,t:16,b:40},showlegend:false,
 xaxis:{type:"date",gridcolor:"#1e293b"},yaxis:{title:"UNIT",gridcolor:"#1e293b"},   // range over 10x: type:"log",dtick:"D2"
 shapes:phases.map(f=>({type:"rect",xref:"x",yref:"paper",x0:f[0],x1:f[1],y0:0,y1:1,line:{width:0},layer:"below",fillcolor:f[2]?"rgba(34,197,94,.14)":"rgba(239,68,68,.14)"})),
 annotations:[...phases.map(f=>({x:mid(f[0],f[1]),y:1,xref:"x",yref:"paper",yanchor:"top",showarrow:false,text:"<b>"+f[3]+"</b>",font:{size:12,color:f[2]?"#4ade80":"#f87171"}})),
  ...pivots.map(p=>({x:p[0],y:p[1],text:p[2],showarrow:true,arrowhead:0,ax:0,ay:-26,font:{size:11}}))]   // on a log axis: y:Math.log10(p[1])
},{responsive:true,displayModeBar:false});
</script></body></html>
```
   Rules: ON A LOG AXIS every annotation y MUST be Math.log10(value) (a raw value like 1895 breaks the whole chart); at most 8 phases (merge minor swings); the X axis is a date axis with real ISO dates (never text labels mixing years and months); regular sampling (yearly or monthly) plus the exact pivots; phases as coloured background bands with their % on top; at most 2 series per chart; for another view (e.g. % per phase) add another <div class="chart"> with horizontal bars (orientation:"h") below, in the same document. For categories without dates use type:"bar". Data lives inside the script (no fetch); if it is approximate, say so in the note.
2) PROCESSES, flows, architectures, hierarchies, timelines, plans -> a valid ```mermaid block (flowchart TD, sequenceDiagram, timeline, gantt, mindmap, erDiagram, stateDiagram-v2). At most ~15 nodes; short labels, in double quotes when they contain spaces, accents or symbols: A["Text (like this)"]; no HTML or emojis inside labels.
3) FLOOR PLANS, spatial schemes, UI mockups, simulations or demos -> one self-contained ```html block with SVG (viewBox, width 100%) or Canvas, same dark style, with readable dimensions/legend.
4) ATTACHED FILES (CSV, Excel) or heavy calculations -> Python (pandas, matplotlib with plt.style.use("dark_background"), figsize=(9,5)) for the code interpreter, ending with plt.show().

Answer structure: one introductory sentence, the visual, then the explanation in prose referring to what the visual shows. Do not explain the code and never say you cannot draw: write the block and the chat renders it.
"""

REMINDER = (
    "\n\n(Visual mode is on: include the right visual following the system rules (call the visual tools if you have them), "
    "and reply in the language of the user's text above -- not in English unless the user wrote in English.)"
)

ICON = (
    "data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' "
    "stroke='currentColor' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>"
    "<path d='M3 3v18h18'/><path d='M7 15l4-4 3 3 5-6'/></svg>"
)


TOOLS_INSTRUCTIONS = """\
[VISUAL MODE ENABLED BY THE USER]
LANGUAGE: always write your answer -- and every text you pass to the tools (titles, labels, notes, series names) -- in the same language the user writes in. These instructions are in English; that never changes the language of your answer.

You have the Visual Tools: chart, heatmap, flow, candlestick, timeline, dashboard, diagram, table, stats, canvas. In this answer you MUST call at least one of them to show the key information visually. They render clean, interactive visuals from plain JSON data. Pick the most fitting one:
- Numbers over time, comparisons, rankings, shares -> chart (kind line/area/bar/hbar/stacked/scatter/donut). Use ISO dates; for cycles pass bands (at most ~8, e.g. ["1971-08-15","1980-01-21","+2330%"]) and markers for the main highs/lows. A second view (e.g. % per phase) -> a second chart call with kind "hbar".
- How a total builds up (P&L, budget changes) -> chart kind "waterfall". Conversion steps -> "funnel". Items scored on several criteria -> "radar". Part-of-whole hierarchy -> "treemap" or "sunburst".
- Values across two dimensions (month x year, weekday x hour, correlations) -> heatmap. Quantities moving between stages (budget, energy, traffic) -> flow (Sankey).
- Daily/weekly prices of a stock, crypto or commodity with open/high/low/close -> candlestick.
- Dated events (history, biography) or a plan with start/end dates (roadmap, project) -> timeline (start/end becomes a Gantt chart).
- An overview or report with several related views (KPIs + charts + table) -> ONE dashboard call instead of many separate tools.
- Processes, decision trees, architectures, sequences, mind maps -> diagram (Mermaid source).
- Items with several attributes -> table; for product/plan comparisons pass best (e.g. {"Price": "min", "Battery": "max"}) and true/false for features. A few headline figures -> stats (add "max" for a gauge/progress). Floor plans, mockups, simulations -> canvas.
DATA ACCURACY: take every figure from your search results or sources when you have them -- never guess or round a record high/low; if sources disagree, use the most cited value and say so in the chart note. Markers must be the real highs/lows with their exact values; the series should use monthly or key-date values rather than only 1 January of each year.
NEVER write ```html, Plotly, Chart.js or Mermaid code blocks yourself: call the tools instead. Call the tools first, then write the answer: one intro sentence, then the explanation referring to the visuals. Do not repeat the plotted data as a list or table.
"""

TOOLS_REMINDER = (
    "\n\n(Visual mode is on: call the visual tools (chart, heatmap, flow, candlestick, timeline, dashboard, diagram, table, stats, canvas) for the visuals -- never write html/plotly code -- "
    "and reply in the language of the user's text above, not in English unless the user wrote in English.)"
)


async def _tool_available(tool_id: str) -> bool:
    try:
        from open_webui.models.tools import Tools as ToolsTable

        tool = await ToolsTable.get_tool_by_id(tool_id)
        return bool(tool) and getattr(tool, "is_active", True) is not False
    except Exception:
        return False


def _tool_installed_sync(tool_id: str) -> bool:
    """Whether the Visual Tools tool exists and is enabled (read once when the filter loads)."""
    if not tool_id:
        return False
    try:
        import sqlite3
        from open_webui.env import DATA_DIR

        con = sqlite3.connect(f"file:{DATA_DIR}/webui.db?mode=ro", uri=True, timeout=2)
        try:
            row = con.execute("select is_active from tool where id=?", (tool_id,)).fetchone()
        finally:
            con.close()
        return bool(row) and row[0] != 0
    except Exception:
        return False  # unknown database (e.g. Postgres): keep the separate switch, as in previous versions


class Filter:
    class Valves(BaseModel):
        priority: int = Field(default=0, description="Order relative to other filters")
        auto_enable_tools: bool = Field(default=True, description="Switch on the Visual Tools tool automatically while Visual Mode is on")
        tool_id: str = Field(default="visual_tools", description="ID of the Visual Tools tool in Workspace -> Tools")
        extra_instructions: str = Field(default="", description="Extra rules appended to the visual-mode instructions")
        separate_switch: bool = Field(default=False, description="Also show a separate 'Visual Mode' switch in the + menu (always shown if the Visual Tools tool is not installed). Off = single switch: ticking Visual Tools turns Visual Mode on. Reload the page after changing it.")

    def __init__(self):
        self.valves = self.Valves()
        self.icon = ICON
        self._has_tool = _tool_installed_sync(self.valves.tool_id)

    @property
    def toggle(self) -> bool:
        # Open WebUI reads this attribute: True = its own switch in the chat (runs only when the user turns it on);
        # False = runs on every request and decides itself, here by whether Visual Tools is ticked.
        return bool(self.valves.separate_switch) or not self._has_tool

    async def inlet(self, body: dict, __user__: dict = None, __metadata__: dict = None) -> dict:
        messages = body.get("messages") or []
        tool_id = self.valves.tool_id.strip()
        use_tools = False
        if tool_id:
            meta = __metadata__ if isinstance(__metadata__, dict) else {}
            selected = list(body.get("tool_ids") or meta.get("tool_ids") or [])
            if tool_id in selected:
                use_tools = True
            elif not self.toggle:
                return body  # single-switch mode and Visual Tools not ticked: Visual Mode is off
            elif self.valves.auto_enable_tools and await _tool_available(tool_id):
                # After the inlet filters, Open WebUI rebuilds metadata["tool_ids"] from body["tool_ids"]
                # and resolves the chat's tools from it, so the id has to go into the body.
                selected.append(tool_id)
                body["tool_ids"] = selected
                meta["tool_ids"] = selected
                use_tools = True

        text = TOOLS_INSTRUCTIONS if use_tools else INSTRUCTIONS
        reminder = TOOLS_REMINDER if use_tools else REMINDER
        if self.valves.extra_instructions.strip():
            text += "\n" + self.valves.extra_instructions.strip() + "\n"
        if messages and messages[0].get("role") == "system" and isinstance(messages[0].get("content"), str):
            messages[0]["content"] = messages[0]["content"].rstrip() + "\n\n" + text
        else:
            messages.insert(0, {"role": "system", "content": text})
        # A short reminder on the latest user turn: models follow it far more reliably than the system prompt alone.
        for message in reversed(messages):
            if message.get("role") == "user":
                if isinstance(message.get("content"), str):
                    message["content"] += reminder
                elif isinstance(message.get("content"), list):
                    message["content"].append({"type": "text", "text": reminder})
                break
        body["messages"] = messages
        return body
