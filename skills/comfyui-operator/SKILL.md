---
name: comfyui-operator
description: Use when driving a local ComfyUI box to generate images, video, or voice/TTS over HTTP (triggers - ComfyUI, "the box", i2v, t2v, img2video, text-to-video, LTX, Wan, Z-Image, Ideogram, Flux, IndexTTS, local render, AI image/video/voice generation). Teaches the HTTP API, the anti-AI realism method, and the composite-real-asset discipline.
---

# ComfyUI Operator

Generic operator playbook for driving a local **ComfyUI** server over HTTP to make photoreal stills, video, and voiceover. This teaches the METHOD (API, engine choice, anti-AI realism, finishing). It is deliberately brand-neutral.

## Project context first (read before rendering anything)

Before you generate a single frame, read the current project's `CLAUDE.md`, `rules.md`, and memory to learn:
- **Box address + hardware + installed engines + launch procedure + per-box operating instructions** — these are CANONICAL in the machine registry: router `<REFERENCES_DIR>/comfyui-boxes.md` → per-box files `comfyui-box-<id>.md` (each holds that box's LAN/local address, GPU/VRAM, torch/ComfyUI versions, portable root, launch scripts/profiles, jail/handoff/ops discipline, installed model roster). *The adopter supplies their own box registry — this skill ships without one.* **Load ONLY the box you were told to use — never another box's file.** Read it before any render — never assume, they change per machine. A LAN box's address may be DHCP — always `curl http://<box>/system_stats` before use.
- **What the project renders** — its product/subject, brand look, compliance limits (nudity/text/logo bans), which pack/product art is "current," and where the real reference photos live.
- **Approval gates** — most projects require sign-off on the CONCEPT before you spend GPU time, and never auto-publish a render. Confirm the project's gate before queuing.

This skill never carries a project's subject, pack art, or approval rules — those live in the project. Box facts (address, hardware, installed engines, launch procedure) live in the machine registry `<REFERENCES_DIR>/comfyui-boxes.md`; project facts (subject, pack art, recipes, approval rules) live in the project.

## 0. The box is a SEPARATE computer (the thing operators forget)

The generators usually run on a different PC on the LAN, not the machine you're on. Consequence:
- **Anything that CHANGES the box** (install a custom node, download a model, swap torch) is not something you run from here. Write a `.ps1` into the project's `tools/` and hand it to the operator to run **from inside the portable root** (`cd <portable>; powershell -ExecutionPolicy Bypass -File .\script.ps1`). Box scripts: ASCII-only (PS 5.1 misparses smart quotes/em-dashes), `param([string]$PortableRoot=$PSScriptRoot)`, resumable downloads (`curl.exe -L -C - --retry 10`), parse-check before handoff.
- **Rendering** (using models already installed) = you do it over HTTP. No operator step needed for an already-approved concept.
- **After any box change, VERIFY before rendering:** node installs → `curl http://<box>/object_info/<NewNodeClass>` must return the class; model downloads → confirm the file landed under the right `models/<subdir>`. A missing node/model fails silently mid-graph.

## 1. The HTTP API (this is the whole interface)

ComfyUI is a plain HTTP server. Everything is these endpoints:

| Endpoint | Method | Use |
|---|---|---|
| `/system_stats` | GET | Confirm the box is up; read VRAM/RAM free |
| `/object_info` · `/object_info/<ClassName>` | GET | Live node schema + valid combo options (the static dump misses dynamic combos) |
| `/prompt` | POST | Queue a workflow — body `{"prompt": <workflow-graph-json>}`, returns `prompt_id` |
| `/history/<prompt_id>` | GET | Poll status; per-node outputs; timing = `execution_success.timestamp − execution_start.timestamp` |
| `/view?filename=..&subfolder=..&type=output` | GET | Download a produced image/video |
| `/upload/image` | POST (multipart) | Upload a reference image/audio/mp4 → lands in the box `input/` (works for wav/mp4 too, despite the name) |
| `/queue` | GET | What's running/pending |
| `/free` | POST `{"unload_models":true,"free_memory":true}` | Unload a resident model before a different heavy job (a video model can hold ~14GB and OOM the next job) |

**The render loop, every time:** build the workflow graph JSON → `POST /prompt` → poll `/history/<id>` until done → download from `/view`.

**Two ways to build the graph:**
- **Generic patcher** — a helper that patches the positive-prompt text node + seed in a saved workflow, then queues. Works for standard graphs.
- **POST-as-is** — for custom prompt nodes the patcher can't reach (edit models, conditioning nodes, multi-prompt graphs), embed the prompt directly in the workflow JSON and queue the whole thing. Promote any reusable raw-queue helper from scratch space into `tools/` — scratch/temp dirs are ephemeral.

Build new workflows by extracting an official template's link topology (`/templates/<name>.json`, flatten subgraphs) rather than hand-wiring — that's how correct graphs get built.

## 2. Engine choice (image / video / voice)

Model names change per box — read the project's installed set. Typical modern roster and what each is FOR:

**Stills**
- **Fast photoreal / best skin, candid UGC** — a distilled turbo model (e.g. Z-Image Turbo): ~80s, owns "fooled-by-iPhone" candor and has no safety filter.
- **Clean editorial portrait / scene control** — a JSON-prompt model (e.g. Ideogram 4): best hair/eyes/color; needs JSON prompts, not prose; has a safety filter that hard-blocks some scenes. ⚠️ **Strict-schema models refuse OFF-SCHEMA prompts as a "safety filter" false positive** (learned 2026-07-22, cost a day): Ideogram 4 requires EXACTLY `high_level_description` (string) + `style_description` {aesthetics, lighting, photo, medium:"photograph", color_palette[UPPERCASE hex]} + `compositional_deconstruction` {background, elements[...]}. An invented top-level key (e.g. `subject_description`) or a missing section makes EVERY render come back as the gray "Image blocked by safety filter" frame — on any OS, any seed. If you get a universal filter stamp on benign content, diff your prompt against the model's documented schema / a known-good prompt FIRST (then roll seed, then reword) — before suspecting the stack. Put age anchors and clothing INSIDE the schema elements or the model chooses for you.
- **Native high-texture 2K** — a heavier base (e.g. Qwen-Image): slow, reserve for special cases.
- **Reference/edit (keep a real subject) or product regen** — an edit model (Qwen-Image-Edit, Flux.2 Klein). ⚠️ Edit models REPAINT faces toward "AI" — never use one on a face when a composite is possible.

**Video**
- **Animate a still (i2v)** — a fast distilled i2v (e.g. LTX): anchors frame 0 pixel-true to your input still; dramatically faster than heavy models. Default for "add motion to this image."
- **Max realism from an LTX-class DEV (non-distilled, CFG>1) model** — benched recipe (2026-07-26, 12-clip A/B): generate at NATIVE training res single-pass (a generative latent upscaler RE-INVENTS faces/skin — worst realism suspect); ~30 steps euler; keep the distilled LoRA OUT of the base pass (official stage-1 values are 0–0.25; ~0.5 belongs to a short low-sigma refine stage only); use the vendor's own long negative prompt (negatives only work at CFG>1 — at CFG 1 ComfyUI skips the uncond pass, so template negatives are dead); STG = core `SkipLayerGuidanceDiT` (its math IS Lightricks STG; LTX-2.3 official block "28", scale 1.0, rescale 0.7, start 0/end 1) — never core `RescaleCFG` on LTX (5-D latent → per-width-column variance artifact); fps 25 not 24; decode WHOLE-CLIP in a fresh process — temporal-TILED decode is a proven ghost/flicker source that gets misblamed on attention backends. Prompt: motion-first, ONE subject action + ONE camera behavior, restrained language, i2v describes only the CHANGE from the anchor.
- **Max human-motion realism** — a heavy model (e.g. Wan 2.2 + realism LoRA): ~40 min/clip; ask before spending it.
- **Real lip-sync to a voiceover** — a speech-to-video model (Wan S2V, audio-driven). i2v/t2v models CANNOT lip-sync — a "mouth moving" prompt produces vague/no motion, and static QA frames can't catch it.

**Voice / TTS**
- Verify which engine actually works on the box (some output silence on certain GPUs). A production pattern: design an ORIGINAL timbre with a voice-designer model from a text description, then clone it with a controllable TTS engine (e.g. IndexTTS-2) that owns delivery.

## 3. The anti-AI realism method (the core craft)

The single highest-value idea, portable across every project:

> **Never let a generative model paint the thing that must be exact.** Faces come out of the BASE render untouched (never re-painted by an edit/face-fix model). A real product's label/logo is COMPOSITED from a real photo, never generated. Video inherits both from a composited anchor still — the video model only adds motion.

Techniques that make faces read human, in order of impact:
1. **Imperfection nouns do ~80% of realism** — visible pores, fine vellus hair, mild under-eye bags, faint laugh lines, slightly asymmetrical features, stray flyaways, slightly chapped lips, "no-makeup / un-retouched / no beauty filter." Use "photograph" as the medium word, not "photorealistic."
2. **Anti-aesthetic language for "too perfect, like art"** — "casual everyday phone photo taken by a friend," boring flat composition, missed exposure, drab colors, careless framing, mid-sentence in-between moment, high-ISO noise.
3. **Sampler + finish** — a texture-preserving sampler (e.g. dpmpp_sde) beats a smooth one for skin. **Finish faces with plain Lanczos upscale (or native res), NEVER an AI upscaler** (UltraSharp/Nomos/Remacri etch lashes / wax skin / crunch = more AI). **Film grain (fine, ~0.28) is the LAST node, at final resolution.**
4. **Flat/even lighting + "completely matte skin, no shine, no specular glare"** kills the oily/plastic look. Drop any "oily T-zone" wording.
5. **Face-fix is a trap on small faces** — upscaling a tiny face crop repaints it cleaner → reads MORE AI. Prefer the raw base face; if you want grit, blend a light face-fix back at ~30% max.

**Compositing a real asset over a placeholder** (product-in-hand, logo, label):
- Render the scene with a PLACEHOLDER stand-in (never try to generate the real label). Force a grip that leaves the front face unobstructed (bottom-corner pinch, not a fist).
- Measure the placeholder's front-face quad (zoom + pixel grid), correct the aspect ratio by extending the quad along its own tilt AWAY from hands/face, warp the real cutout on.
- **Every finger/occluder that touched the placeholder front must end up IN FRONT of the composited asset** — polygon-restore each from the original (trace tight; stop at the shadow boundary or you pull dark pixels onto the asset).
- Use a pre-cut solid-alpha RGBA cutout so the tool doesn't re-run background removal and bite a hole in a bright edge. For warm-lit scenes, pre-warm the cutout so it doesn't read pasted/cool.

## 4. Video specifics (distilled i2v)

- **Dims ÷32; frame count must be 8n+1** (121 / 241 / 481…).
- **Distilled models are locked at cfg 1 → the prompt is the ONLY motion lever.** Motion-first, literal, chronological; name the camera move; one realism tag; lighting last. NEVER "slow/slowly/gentle" (reads near-static); ALWAYS a "constant real-time motion the whole time" clause (removes the frozen-anchor opening — no head-trim needed).
- **Flicker/seams every N frames** = temporal VAE tiling too low → set `temporal_size` high (whole clip).
- **Drift budget = length by motion class.** The composited label starts pixel-true and drifts with time × motion. Static prop tolerates long clips (hero text ~19s); a handheld held-label is ~4.8s before the art warps. **Budget length for the label/text, not the face** — faces hold far longer. Put the label-critical beat EARLY.
- **Resolution × max length is a VRAM ceiling** — roughly, double the megapixels → halve the max clip length. Past the knee the render doesn't crash, it slows to a crawl (RAM offload) then OOMs.
- **Finish = usually nothing** (ship native fps/res; native texture reads phone-real). 1080p delivery via local ffmpeg lanczos, NEVER an AI upscaler (OOMs AND waxes faces). Seamless loop = crossfade the tail into the head. Grain OFF by default for video.
- **Lip-sync spots:** generate the VO first, drive a speech-to-video model with it (brief prompt beats detailed — let the audio own the motion), QA lip motion with a mouth-region frame-diff vs the audio envelope (never stills). S2V regenerates everything (label garbles) → cut in a short label-true i2v insert during a label beat. Watch for a constant A/V offset (mouth leads audio) — fix by padding the video head in assembly, don't re-render.

## 5. Voice specifics

- **Inflection is the product** — a technically clean read with a flat OR over-cooked contour IS the AI tell.
- **Design an original voice, never clone a real/celebrity voice** (right-of-publicity). Put age IN the description (target the market's age); never pitch-shift for age (sounds witchy/frail).
- **The one text lever that works is the COMMA** (real pause + re-planned contour). CAPS and ellipses do nothing (the normalizer strips them).
- **Emotion vector FLATTENS the contour as it strengthens** — keep values ≤0.6, mix with a calm base, alpha 0.6–0.8, never max vector + alpha together.
- **Per-line emotion arc, not one emotion per read:** split the script by beat, generate each line as its own job with the SAME reference (voice stays consistent, emotion doesn't leak), normalize every segment (same sample rate/bit depth/mono) before concat.
- **Metrics pre-rank; a human ear signs off.** f0/RMS catch monotone and pitch-band fails only; they cannot hear breathiness or AI cadence. Over-expressive reads AI just like flat does — the human zone is the calm middle.

## 6. Seeds, judging, hygiene

- Queue 2–3 seeds per prompt, then collect. Seeds differ mainly in BEHAVIOR (does it follow the arc / keep the grip) more than raw quality — pick by behavior first.
- **Read/watch every render with your eyes.** A flat gray frame = a safety-filter block (roll seeds → reword → switch to the no-filter engine). Watch video winners end-to-end, not just QA frames.
- **Output hygiene:** after the user accepts a final, delete every generated image/video from failed candidates, tests, QA extracts, intermediate encodes, and duplicates. Keep only the user-accepted final plus non-media reproducibility artifacts such as scripts and settings. If the user rejects the result and no final exists, delete all generated media for that run when cleanup is authorized. Deletion still requires explicit approval.

## 7. Tool-agnostic prompting for cloud image tools (when NOT using the box)

If the project renders on a cloud image model instead of the box, the same discipline applies plus:
- **One image per message**; lead with subject noun + concrete visual facts, not mood adjectives; always end with an explicit constraints block.
- **Reference-image mode for any real product** — text-to-image invents generic packaging that breaks trust. Restate a PRESERVE/ADD-NOTHING list every follow-up message (drift compounds).
- **Describe the PHYSICAL product** (form factor, real dimensions, what it is NOT, an in-scene scale anchor) — flat artwork has no 3D info, so the model invents rigid slabs.
- **Literal copy in quotes marked EXACT TEXT** with placement/color/weight, plus "no extra words, no duplicate text."
- **Ad-creative composition (generic):** critical content in the central 70–80% safe zone; one CTA; ≤2 fonts; text under ~20% of area; render at native platform sizes, crop in post, never stretch.

Common paid-ad creative sizes: Meta/IG feed 1080×1080, portrait 1080×1350, Story/Reels 1080×1920; Google Responsive landscape 1200×628, square 1200×1200; Google Display 300×250 / 728×90 / 336×280 / 160×600 / 320×50; X single image 1200×675.

## 8. QA before delivery

- Face: matte, pores visible, untouched by any edit model. Grip: touching fingers in front of the asset. Asset: real label composited, legible, no placeholder bleed, plausible size. Scene: reads like a real photo, not editorial art. Finish: correct res path + grain last (image) / native fps (video). Compliance: only the project's current/approved asset, within its content limits, nothing published without the project's sign-off.
