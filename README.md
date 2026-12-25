# HyVis - Hydrus Tagger

HyVis is a vibecoded local autotagger for your [Hydrus client](https://hydrusnetwork.github.io/hydrus/) with a CLI and desktop GUI. It tags your media using AI tagging models and gives you plenty of options to filter the output.

How it works: First, it queries Hydrus (using tags, open pages, ...) to gather the images / videos you want to process.  
Next, it reads those files, runs them through one or more tagging models to predict tags, and filters / formats the output tags according to your configured rules (thresholds etc.).  
Finally, it writes the resulting tags back to the Hydrus tag service(s) you choose.

HyVis reads files directly from your disk using paths retrieved from Hydrus, so it must run on the same machine (or have direct storage access) as your Hydrus client (files stored on a NAS or network share haven't been tested).

## Table of Contents

- [Some Key Features](#some-key-features)
  - [Showcase](#showcase)
- [Installation](#installation)
- [Usage](#usage)
  - [Desktop Interface (GUI)](#desktop-interface-gui)
  - [HyVis CLI](#hyvis-cli)
  - [Configuration](#configuration)
  - [Supported File Types and Models](#supported-file-types-and-models)
- [FAQ](#faq)

---

## Some Key Features

- **Desktop GUI (**`hyvis-gui`**)**: Qt-based UI to hopefully make the creation/editing of HyVis TOML config files more comfortable
- **File Fetching**: Fetch files from Hydrus using [open pages](CONFIGURATION.md#hydruspage_queries) (practically WYSIWYG), [tag search queries](CONFIGURATION.md#hydrustag_queries), or by supplying `--extra-hash-file` (for [wd-e621-hydrus-tagger](https://github.com/Garbevoir/wd-e621-hydrus-tagger) compatibility)
- **Client Previews**: [Preview](CONFIGURATION.md#hydruspreview) files that are about to be processed (or were rejected) in Hydrus before tagging begins
- **Multi-Model Support**: Run [multiple models](CONFIGURATION.md#inferencemodels) sequentially with global or per-model filter overrides
- **Video / Animation Support**: Opt-in [frame sampling and max-score merging](CONFIGURATION.md#video) for videos (`MP4`, `WebM`, `MKV`, etc.) and multi-frame animated images (`GIF`, `APNG`, `WebP`, `AVIF`, `JXL`, etc.) using PyAV / FFmpeg.
  - Note that HyVis doesn't currently support any tagging model that is capable of understanding temporal content / natively handling video input. Frame extraction is thus more of a workaround to use static image taggers for video tagging
- **Output Filtering**: Comprehensive settings for confidence thresholds, namespace prefix mappings, replacements, subset limits, and category filtering

### Showcase

- GUI

<p align="center"><a href=".assets/gui_hydrus_page.png"><img src=".assets/gui_hydrus_page.png" alt="Main Page" width="100%"></a></p>

<table align="center">
  <tr>
    <td align="center"><b>Models Page</b></td>
    <td align="center"><b>Model Tryout</b></td>
  </tr>
  <tr>
    <td><a href=".assets/gui_models_page.png"><img src=".assets/gui_models_page.png" alt="Models Page" width="100%"></a></td>
    <td><a href=".assets/gui_model_tryout.png"><img src=".assets/gui_model_tryout.png" alt="Model Tryout" width="100%"></a></td>
  </tr>
</table>

<details>
  <summary>More GUI screenshots</summary>
  <table align="center">
    <tr>
      <td align="center"><b>Video &amp; Animation Page</b></td>
      <td align="center"><b>Output Filter + Error</b></td>
      <td align="center"><b>Launch Dialog</b></td>
    </tr>
    <tr>
      <td><a href=".assets/gui_video_page.png"><img src=".assets/gui_video_page.png" alt="Video &amp; Animation Page" width="100%"></a></td>
      <td><a href=".assets/gui_filters_page.png"><img src=".assets/gui_filters_page.png" alt="Output Filter Page Including Error" width="100%"></a></td>
      <td><a href=".assets/gui_preflight_launch_dialog.png"><img src=".assets/gui_preflight_launch_dialog.png" alt="Preflight Launch Dialog" width="100%"></a></td>
    </tr>
  </table>
</details>

- CLI

<https://github.com/user-attachments/assets/41b6b7ac-1545-40ce-be31-4fa24bfe13e8>

---

## Installation

### 1. Prerequisites

- git | [Installation Guide](https://git-scm.com/book/en/v2/Getting-Started-Installing-Git)
- Python 3.12 to 3.14 is recommended
  - Dependencies may not be up to date for 3.15+ yet, like `pillow-jxl-plugin`. If you don't care about JPEG XL support, this is whatever probably
  - Python 3.11 is currently supported but may be dropped soon (due to PyAV v19+ requiring Py 3.12+)
- Local [Hydrus client](https://hydrusnetwork.github.io/hydrus/introduction.html) to connect to with [Client API enabled](https://hydrusnetwork.github.io/hydrus/client_api.html).

### 2. Clone the Repository

Open a terminal and enter the following (git will create a `HyVis` folder for you):

```bash
git clone https://github.com/DraconicDragon/HyVis.git
cd HyVis
```

#### 2.5 Optional: Interactive Setup (Installer + Updater)

After `git clone`-ing this repository, you can run the interactive setup to create a `.venv`, install HyVis (incl. GUI), and choose your preferred backend (PyTorch/ONNX):

*(Prefer manual setup? Continue with steps 3-5 below.)*

- **Linux / macOS(?):**

  ```bash
  chmod +x setup_linux.sh
  ./setup_linux.sh
  ```

- **Windows:**  
  Double-click `setup_windows.bat` (or run `setup_windows.bat` from a terminal).

You can also re-run the setup to update HyVis later on.

### 3. Create and Activate a Virtual Environment

Create the virtual environment:

```bash
python -m venv .venv
```

Activate the virtual environment:

- **Linux / macOS:** `source .venv/bin/activate`
- **Windows (CMD):** `.venv\Scripts\activate.bat`
- **Windows (PowerShell):** `.venv\Scripts\Activate.ps1`

> [!TIP]
> Whenever you want to install a package (e.g. with `pip`; see below) to HyVis or run HyVis itself, remember to be in an activated venv. If you are outside a venv, it's likely the packages will be installed to your system's Python location

### 4. Install HyVis

Install HyVis and its core dependencies:

```bash
pip install .
```

### 5. Install an Inference Backend

HyVis supports PyTorch and ONNX backends. You do not need to install both; choose the one that matches the models you plan to run if you want to save space. PyTorch is recommended for broader model compatibility.

> **Hardware Support Note:** HyVis is made and tested on an x86_64 CPU and an Nvidia consumer GPU. AMD ROCm, Intel GPU, Apple silicon and similar configurations are untested since I don't have the respective hardware. If you run HyVis on these platforms, you may need to install the corresponding backend packages manually (e.g., `onnxruntime-rocm`). It is possible that a few-line code change may or may not be needed to support other hardware-specific libraries.  
Feedback on alternative hardware configurations is welcome.

#### Option A: PyTorch Backend (Recommended)

- **CPU Only:**

  ```bash
  pip install "torch>=2.7.1" "safetensors>=0.6.2" "timm>=1.0.22" "transformers>=5.10.0" "einops>=0.8.0"
  ```

- **NVIDIA GPU (CUDA):**

  ```bash
  pip install "torch>=2.7.1" "safetensors>=0.6.2" "timm>=1.0.22" "transformers>=5.10.0" "einops>=0.8.0" --index-url https://download.pytorch.org/whl/cu128 --extra-index-url https://pypi.org/simple
  ```

> NOTE: If you have a Maxwell (eg: GTX 9xx), Pascal (GTX 10xx/Tesla P100/P40) or Volta (V100) GPU (or older), then you **MUST** switch out `cu128` in the install command above to `cu126` or `cu124`.  
`cu128` dropped support for sm_50, sm_60 and sm_70.
Otherwise your GPU should support cu128 and you may even increase value to `cu132` or higher - given that your drivers are up to date (I don't know about any practical differences of different CUDA versions)

*Tip for advanced users: If you are using `uv` to follow these steps you can add `--torch-backend=auto` and it should automatically install the correct torch version.

#### Option B: ONNX Backend

*Note: Some models, such as [JTP-3](SUPPORTED_MODELS.md#jtp-3) / [Hydra 3.5](SUPPORTED_MODELS.md#hydra-35), are not available in ONNX format.*

- **CPU Only:**

  ```bash
  pip install "onnxruntime>=1.17.3"
  ```

- **NVIDIA GPU:**

  ```bash
  pip install "onnxruntime-gpu>=1.17.3"
  ```

> On Linux (the same may be true for Windows, I don't have firsthand knowledge on this) you may need to install CUDA and cuDNN manually through your package manager or whatever the correct method is for your specific system/distro.

---

## Updating

You can update HyVis by using the commands below *or* use the `setup_*` scripts in the repository root.  
The scripts assume the setup scripts were used for installation / the installation steps were followed, so if you are an advanced user and installed HyVis some other way, then you may not want use the scripts (though they should work if you followed the install steps using `uv`).

```bash
cd HyVis
source .venv/bin/activate      # Linux / macOS
# .venv\Scripts\activate.bat      # Windows CMD
# .venv\Scripts\Activate.ps1      # Windows PowerShell

git pull
pip install .
```

---

## Usage

### Desktop Interface (GUI)

You can launch the desktop configurator to visually create and edit HyVis configuration files. It also gives you a simple option to launch HyVis from the GUI.
While the venv is activated, enter the following:

```bash
hyvis-gui

# You can also launch hyvis-gui directly without activating venv:
./.venv/bin/hyvis-gui           # Linux / macOS
.\.venv\Scripts\hyvis-gui.exe      # Windows
```

Two things you may want to know about:

- Tooltips are on practically every element and show on mouse hover
- You can interact with the issue items in the issues panel though left-clicking, which will take you to the erroneous page/widget
  - Right-clicking will allow you to copy the issue message

### HyVis CLI

You can run the HyVis CLI utility in an activated venv using the `hyvis` command by passing the path to your configured TOML file:

```bash
hyvis path/to/config.toml

# Resume an unfinished run 
# resuming will read the config linked to the unfinished run from the database 
hyvis --resume

# You can also launch hyvis directly without activating venv:
./.venv/bin/hyvis           # Linux / macOS
.\.venv\Scripts\hyvis.exe      # Windows
```

### Configuration

HyVis uses TOML configuration files to define your Hydrus API connection, search rules, models and output filtering.  

To get started you can create a copy of one of the examples in the `config_examples/` directory and modify the copy to your liking (if you use the GUI then there's probably no need for this).

> [!NOTE]
> All configured models in a config run against the **same** set of queried files. If you want separate queries tied to specific models (e.g. Query A -> Model A, Query B -> Model B), use separate config files.

For a comprehensive list of all configuration options, see the [Configuration Guide](CONFIGURATION.md). You may want to have this open while checking the example configs and editing/creating your own.

> [!TIP]
> **Model Downloads & Local Storage:**  
> HyVis attempts to automatically download required model files from HuggingFace to its cache (look up the default HuggingFace cache directory for your OS if you need to know that).  
> You can customize `source` for each model in two ways:
>
> - **Local directory**: Use an absolute path (e.g. `source = "/path/to/model_folder"`) or prefix a path with `local:` to load files from disk without HuggingFace network requests. Existing paths are detected as local automatically.
> - **Advanced - Custom Hugging Face repo**: Provide a repository ID (e.g. `source = "username/my-custom-model"`) to download from an alternative repository or community fork.

**Available example configs:**

- [`config.example.toml`](config_examples/config.example.toml) - Example config file with nearly all available options + some comments. Reading the configuration guide over the comments is preferred though

- [`tagging_example.toml`](config_examples/tagging_example.toml) - Generic example config for general tagging of files using a model with basic default settings - *likely a good starting point for most users*

- [`dan_rating_only.toml`](config_examples/dan_rating_only.toml) - Example config that utilizes output filter options to only send the rating tag with the highest confidence score

- [`tagging_multi_model.toml`](config_examples/tagging_multi_model.toml) - A more advanced example config that uses 2 models (one outputting Danbooru tags, the other E621 tags) to tag files and puts each model's output in separate tag services

>[!TIP]
> If a run was interrupted after inference during the "Push" phase, or if you ran with `--infer-only`, all tags remain safely queued in the database. Run `hyvis <config.toml> --push-only` whenever you are ready to send them to Hydrus.

### Supported File Types and Models

- For supported file types / MIME types, please see [SUPPORTED_FILETYPES.md](SUPPORTED_FILETYPES.md)
- For supported and recommended models, please see [SUPPORTED_MODELS.md](SUPPORTED_MODELS.md)

## FAQ

Nobody actually asked these but these are what I think someone might ask.

Q: Can I try models before starting a run/outside of HyVis as like a model preview thing?  
A: Yes, but only through the UI. You can access the model tryout window through the menu bar `Tools > Model Tryout...` or through the model's page "Tryout" button, located at the bottom of the model details card.

Q: Can I delete any of the `.db` files because they got large (or whatever)?  
A: Do NOT delete `hyvis.db` unless you are absolutely sure of what you are doing. However, you may delete `cache.db` - it just contains tag probability data so HyVis doesn't run inference again on a file it already worked on before. For example if you lowered the threshold from what you had previously and there are re-occurring files from the queries

Q: Hydrus executable manager compatibility?  
A: Uhhhhhhh, needs HyVis to have a daemon or such, which it doesn't right now. I will see when exe manager is finished (I don't think using HyVis through exe manager would be even remotely efficient but that's a separate matter)
