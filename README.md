# Visual Mode for Open WebUI

A toggleable [Open WebUI](https://github.com/open-webui/open-webui) filter that makes the model answer with **readable visuals** when you want them -- and stays completely out of the way when you don't.

Turn it on from the chat's **+** menu and the model adds the right visual to its answer:

| Content | Visual |
|---|---|
| Prices, time series, cycles, comparisons, percentages, rankings | Interactive **Plotly** chart (real date axis, coloured up/down phase bands, labelled highs/lows), opened as an Artifact |
| Processes, flows, architectures, hierarchies, timelines, plans | **Mermaid** diagram rendered inline |
| Floor plans, spatial schemes, UI mockups, simulations, demos | Self-contained **HTML/SVG/Canvas** artifact |
| Attached CSV/Excel, heavy calculations | **Python** (pandas + matplotlib) for the code interpreter |

![Example: gold price cycles 1971-2026](docs/example-chart.png)

## Why a filter and not a system prompt

* **Opt-in per chat.** It is a toggle filter (`self.toggle = True`): nothing is added to your prompts while it is off.
* **Readable by design.** Instead of a vague "use charts" hint, the model gets a tested Plotly skeleton tuned for Open WebUI's narrow artifact panel (~450 px), plus strict Mermaid syntax rules -- the two things that usually make LLM charts unreadable or broken.
* **Your language, always.** The instructions are in English, but the model is told to answer -- including every title, label and note inside the visuals -- in the language the user writes in.

## Install

1. In Open WebUI go to **Admin Panel -> Functions -> + (New Function)**.
2. Paste the contents of [`visual_mode.py`](visual_mode.py) and save.
3. Enable it, and use the **...** menu -> **Global** so it is available for every model (or attach it to specific models in *Workspace -> Models*).
4. In a chat, open the **+** menu next to the input and switch on **Visual Mode**.

Artifacts must be enabled (they are by default) for HTML charts to open in the side panel. Charts load Plotly from the jsDelivr CDN, so the browser needs internet access.

## Valves

| Valve | Default | Purpose |
|---|---|---|
| `priority` | `0` | Order relative to other filters |
| `extra_instructions` | `""` | Extra rules appended to the visual-mode instructions (e.g. a house colour palette) |

## Model notes

Works best with capable models (e.g. Qwen 3.5/4 30B+, GPT-class, GLM, MiniMax via OpenRouter). Very small local models (~2B) usually cannot write valid Plotly/Mermaid code.

Tested with Open WebUI 0.13.5.

## License

MIT
