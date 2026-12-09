<p align="center"><img src="docs/icon.png" width="96" alt="Visual Mode icon"></p>

# Visual Mode + Visual Tools for Open WebUI

Make any model in [Open WebUI](https://github.com/open-webui/open-webui) answer with **clean, interactive visuals** -- charts, heatmaps, Sankey flows, candlesticks, timelines and Gantt charts, dashboards, diagrams, comparison tables, KPI cards and gauges, floor plans and mockups -- right inside the chat, in the user's own language.

The project has two parts. Use either one, or both together (recommended):

| File | Open WebUI type | What it does |
|---|---|---|
| [`visual_tools.py`](visual_tools.py) | **Tool** (`class Tools`) | Ten tools the model calls with plain JSON data: `chart`, `heatmap`, `flow`, `candlestick`, `timeline`, `dashboard`, `diagram`, `table`, `stats`, `canvas`. The tool renders a themed, responsive embed in the chat, so the result always looks right -- the model never writes plotting code. |
| [`visual_mode.py`](visual_mode.py) | **Function -> Filter** (`class Filter`) | Per-chat visual mode with **a single switch**: tick **Visual Tools** in the **+** menu and Visual Mode comes on with it, telling the model to always add the right visual through the tools. Without Visual Tools installed it shows its own *Visual Mode* switch and falls back to tested Plotly / Mermaid / SVG code blocks. When off, it adds nothing. |

![Showcase: errors, table, KPI cards, canvas, bar chart, donut, stacked bars, light-mode chart](docs/showcase.png)

## Visual Tools

| Tool | Use it for | Highlights |
|---|---|---|
| `chart` | Any numeric data: time series, cycles, comparisons, rankings, shares, budgets, conversion steps, scores, hierarchies | Plotly; `line`, `area`, `bar`, `hbar`, `stacked`, `scatter`, `donut`, `funnel`, `waterfall` (green/red steps, totals), `radar` (items over several criteria), `treemap` and `sunburst` (`[label, parent, value]` or nested objects). Real date axis (ISO dates, years, quarters like `2025-Q4`), automatic log scale when values span over 30x, shaded up/down **bands** for phases/cycles, labelled **markers** for highs and lows, unified hover, collapsible sortable data table, up to 8 series in a colour-blind-safe palette |
| `heatmap` | Values across two dimensions: returns by month and year, activity by weekday and hour, correlation matrices | Matrix, `[x, y, value]` triplets or nested objects; diverging red/blue scale when values cross zero, values printed in the cells when they fit |
| `flow` | Budgets, energy, traffic, migrations: quantities moving between stages | Sankey from `[source, target, value]`; links coloured by their source |
| `candlestick` | Stock, crypto, commodity or FX prices | OHLC candles with optional volume pane, plus the same bands and collision-free markers as `chart` |
| `timeline` | History, biographies, milestones, roadmaps, project plans | Single-date events -> vertical timeline with groups and up/down tones; events with `start`/`end` -> Gantt chart, with single-date events drawn as milestones |
| `dashboard` | Overviews and reports | One embed with a responsive grid of panels: `stats`, `chart` (any kind), `heatmap`, `flow`, `candlestick`, `timeline`, `table`, `text`; half or full width; enlarge grows every chart |
| `diagram` | Processes, flows, architectures, timelines, gantt plans, mind maps, sequences, ER and state diagrams | Mermaid 11, themed; automatically quotes labels with brackets/accents when the first parse fails, shows the error and source instead of a blank box |
| `table` | Specs, option comparisons, feature matrices, schedules | Sortable columns, numeric alignment, sticky header; `true`/`false` render as a green check / red cross and `best` (`{"Price": "min", "Battery": "max"}`) highlights the winning cell per column |
| `stats` | A few headline figures | KPI cards with up/down arrows (`"good": false` flips colours where up is bad); add `max` for a **gauge**, or `"style": "bar"` for a progress bar |
| `canvas` | Floor plans, layouts, UI mockups, geometry, simulations, small demos | Free SVG or HTML+JS in the same theme, auto-sized |

Labels never overlap: after Plotly lays out the axes, every phase label and marker label is measured in pixels, phase labels are stacked in rows and each marker label is moved to the free spot that hits no other label, point or line.

Every visual has a small toolbar: **enlarge** (grows it inside the chat), **full screen** (centred, enlarged automatically), and **download** -- charts as PNG, SVG or CSV, diagrams as PNG, SVG or Mermaid source, tables as CSV or HTML, KPI cards, timelines and dashboards as HTML, canvases as PNG, SVG or HTML.

**API clients.** Rich embeds need the Open WebUI web app. When a tool is called without a browser session (the OpenAI-compatible API, bots, scripts), it returns Markdown instead -- tables, bullet lists, a ```` ```mermaid ```` block -- so the answer still carries the information (valve `text_fallback`).

The model only passes data, for example:

```json
chart(title="Gold 1971-2026 (USD/oz)", kind="line", y_label="USD/oz",
      series=[["1971-08-15",35],["1980-01-21",850],["1999-07-20",253],["2011-09-06",1895]],
      bands=[["1971-08-15","1980-01-21","+2330%"],["1980-01-21","1999-07-20","-70%"]],
      markers=[["1980-01-21",850,"Peak 1980"],["1999-07-20",253,"Low 1999"]])
```

Inputs are parsed leniently (JSON, Python literals, code fences, `{"label": value}` maps, `{x:[], y:[]}` objects), and a bad payload returns a short error that tells the model how to retry. Markers on a single line are merged into it, so the line always passes through the highs and lows it labels. Truncated JSON (a missing closing bracket) and over-nested series are repaired automatically. After rendering, the tool tells the model the visual is already on screen, so it explains it instead of repeating the data.

<p align="center"><img src="docs/example-chart.png" width="45%" alt="Gold chart with phase bands"> <img src="docs/example-diagram.png" width="45%" alt="Mermaid flowchart"></p>
<p align="center"><img src="docs/gallery.png" width="92%" alt="Waterfall, funnel, radar, treemap, sunburst, heatmap, Sankey flow, candlestick and Gantt chart"></p>
<p align="center"><img src="docs/example-dashboard.png" width="70%" alt="Dashboard with KPI cards, gauge, charts and comparison table"></p>

### Valves

| Valve | Default | Purpose |
|---|---|---|
| `theme` | `auto` | `auto` follows the theme Open WebUI is showing (and matches its background colour exactly); `dark` or `light` force one. Each user can override it in the tool's user valves |
| `chart_height` | `420` | Chart height in px (width is always responsive) |
| `show_data_table` | `true` | Collapsible, sortable data table under every chart |
| `max_points` | `5000` | Points per series before even thinning |
| `text_fallback` | `true` | Return Markdown instead of an HTML embed to clients without a browser session |
| `plotly_url` / `mermaid_url` | jsDelivr | Self-host the libraries if your browser has no internet access |

## Visual Mode (filter)

* **Opt-in per chat.** Nothing is added to your prompts while it is off.
* **One switch.** With Visual Tools installed, the filter has no switch of its own: ticking *Visual Tools* in the **+** menu turns Visual Mode on, and unticking it turns it off. Prefer a separate *Visual Mode* switch? Set the valve `separate_switch` to on and reload: turning it on then enables Visual Tools for that message automatically (valve `auto_enable_tools`, tool id in `tool_id`). The model is told to call the tools and never to hand-write chart code; only if Visual Tools is not installed does it fall back to a tested Plotly skeleton tuned for the narrow artifact panel, strict Mermaid rules, SVG/HTML plans and Python for attached files.
* **Your language, always.** The instructions are in English, but the model is told to answer -- including every title, label and note inside the visuals -- in the language the user writes in.

Valves: `priority` (filter order), `auto_enable_tools` (default on), `tool_id` (default `visual_tools`) and `extra_instructions` (extra rules, e.g. a house palette).

## Install

**Visual Tools**
1. *Workspace -> Tools -> + (New Tool)*, paste [`visual_tools.py`](visual_tools.py), save.
2. Enable it per chat (**+** menu -> *Tools*), or attach it to models in *Workspace -> Models -> Tools* so it is always available.
3. For best results set the model's *Function Calling* to **Native** (*Model -> Advanced Params*) if the model supports tool calling.

**Visual Mode**
1. *Admin Panel -> Functions -> + (New Function)*, paste [`visual_mode.py`](visual_mode.py), save.
2. Enable it and mark it **Global** (**...** menu), or attach it to specific models.
3. In a chat, tick **Visual Tools** in the **+** menu. That is all: Visual Mode comes on with it (install the tool with the id `visual_tools`). Without Visual Tools, switch on **Visual Mode** from the same menu instead.

> Publishing on openwebui.com: upload `visual_tools.py` under **Tools** and `visual_mode.py` under **Functions**. The Tools section only accepts files with a `class Tools`, which is why the filter is rejected there.

Embeds load Plotly and Mermaid from the jsDelivr CDN, so the browser needs internet access (or point the valves at a self-hosted copy).

## Model notes

Tool calling works best with models trained for it (Qwen 3.5/4, Llama 3.1+, GPT-class, GLM, MiniMax, Mistral...). Very small local models (~2B) often fail to call tools or write valid chart code.

Tested with Open WebUI 0.13.5.

## License

MIT
