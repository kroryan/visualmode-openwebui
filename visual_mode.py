"""
title: Visual Mode
author: kroryan
author_url: https://github.com/kroryan/visualmode-openwebui
description: Chat toggle. When on, the model answers with readable visuals -- Plotly charts, Mermaid diagrams, SVG/HTML plans and mockups, or Python analysis -- in the user's own language. When off, it adds nothing.
version: 1.3.0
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
   Rules: the X axis is a date axis with real ISO dates (never text labels mixing years and months); regular sampling (yearly or monthly) plus the exact pivots; phases as coloured background bands with their % on top; at most 2 series per chart; for another view (e.g. % per phase) add another <div class="chart"> with horizontal bars (orientation:"h") below, in the same document. For categories without dates use type:"bar". Data lives inside the script (no fetch); if it is approximate, say so in the note.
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


class Filter:
    class Valves(BaseModel):
        priority: int = Field(default=0, description="Order relative to other filters")
        extra_instructions: str = Field(default="", description="Extra rules appended to the visual-mode instructions")

    def __init__(self):
        self.valves = self.Valves()
        self.toggle = True  # shows a switch in the chat; the filter only runs while the user has it on
        self.icon = ICON

    async def inlet(self, body: dict, __user__: dict = None) -> dict:
        messages = body.get("messages") or []
        text = INSTRUCTIONS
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
                    message["content"] += REMINDER
                elif isinstance(message.get("content"), list):
                    message["content"].append({"type": "text", "text": REMINDER})
                break
        body["messages"] = messages
        return body
