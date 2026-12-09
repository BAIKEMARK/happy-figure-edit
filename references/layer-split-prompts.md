# Universal Visual-Grammar Layer Decomposition Guide

**Do NOT force a single fixed domain schema (like Knowledge Graphs or Electrochemistry) onto every figure.**
Instead, always inspect the user's input image first and dynamically define **3 to 6 semantic layers** using the **Universal Visual Grammar** below, naming each layer in the user's actual domain.

## Universal 5-Layer Visual Grammar (Domain-Agnostic)

| Layer Slot | Universal Visual Role | Applies to Architecture / Software | Applies to Bio / Chem / Physics | Applies to Posters / UI / Charts |
| :--- | :--- | :--- | :--- | :--- |
| **L1 · `backdrop` / `containers`** | Canvas, outer frames, swimlanes, substrates, panel fills | Column frames, colored module boxes | Vessel borders, electrodes, cell membranes, axes | Background scenery, card frames, grid panels |
| **L2 · `regions` / `fields`** *(optional)* | Continuous phases, heatmaps, translucent zones, shading | Grouping halos, Venn/domain regions | Solvent domains, phase regions, concentration fields | Gradients, highlight bands, map choropleths |
| **L3 · `objects` / `entities`** | Standalone visual subjects & discrete graphic components | Document cards, icons, UI windows, mini-graphs | Molecules, proteins, organelles, nanoparticles | Product hero, avatars, photos, badges, charts |
| **L4 · `flows` / `relations`** | Directed connectors, trajectories, reactions, moving particles | Flow arrows, brackets, feedback loops | Ion spheres (`Li+`), transport arrows, reaction paths, bonds | Callout lines, timelines, pointer arrows |
| **L5 · `annotations` / `text`** | All typography, titles, formulas, legends & leader callouts | Titles, headers, labels, bullet points | Chemical formulas, axis ticks, species labels | Headlines, subtitles, prices, captions |

> **Dynamic Layer Count Rule**:
> - Simple flowcharts or posters with no continuous field/region layer → **4 layers** (skip L2).
> - Complex multi-scale scientific mechanisms → **5 layers** (L1–L5).
> - Photography / multi-plane illustration scenes → **4–6 depth planes** (Sky / Far BG / Midground / Foreground Objects / UI Text).

---

## General Alignment Prompt Rules (Always Include)

- Keep **exact 1:1 pixel coordinates, scale, aspect ratio, and framing** of the source image. Zero cropping, shifting, or resizing.
- **Layer 1 (Base)** is an opaque canvas containing only structural containers, frames, or backdrop.
- **Layers 2–N (Foregrounds)** must be isolated on a **transparent RGBA background** (or pure flat `#FFFFFF` if the model outputs RGB) with zero bleed from other layers.

---

## Ready-to-Use Adaptation Template (Fill `[...]` from Visual Inspection)

```text
Split the reference image into N exact pixel-aligned functional layers (identical canvas dimensions and coordinates, zero shifting or cropping):

- Layer 1 ([Domain Base Name], opaque): Keep ONLY [outer frames / background / substrates / colored panels]. Remove all [objects, arrows, and text].
- Layer 2 ([Domain Regions/Objects Name], transparent RGBA): Keep ONLY [list concrete visual elements visible in this image]. Remove all other elements.
...
- Layer N ([Annotations & Typography], transparent RGBA): Keep ONLY all text, titles, formulas, and leader lines at exact original coordinates. Remove all graphics, boxes, icons, and arrows.
```

## Example Presets

1. **System / Software Architecture (e.g., Docs2KG, Agent Pipelines)**:
   `Containers & Colored Panels` → `Icons & UI Widgets` → `Core Graphs / Sub-Diagrams` → `Flow Arrows & Feedback Loops` → `Titles & Text`
2. **Scientific Mechanism (e.g., Electrochemistry, Biology, Materials)**:
   `Canvas, Frames & Substrate/Membrane` → `Solvent/Phase Domains` → `Molecules / Organelles / Bonds` → `Mobile Ions & Kinetic Arrows` → `Scientific Labels & Leader Lines`
3. **Data Dashboard / Product Poster**:
   `Backdrop & Card Containers` → `Hero Visuals / Charts / Icons` → `Badges & Connector Callouts` → `Headlines & Body Typography`
