# Supported Filetypes

HyVis uses MIME types and frame counts detected by Hydrus to decide which files to process. Unsupported files matched by a query are automatically rejected for processing.

---

## Table of Contents

- [Images](#images)
- [Animations](#animations)
- [Video](#video)
- [Unsupported File Types](#unsupported-file-types) (Audio, Applications, Project files, Archives, ...)

---

## Images

| Filetype | Extension | MIME Type | Supported | Notes |
| --- | --- | --- | :---: | --- |
| JPEG | `.jpeg`, `.jpg` | `image/jpeg` | ✅ | |
| PNG | `.png` | `image/png` | ✅ | For APNG see [Animations](#animations) |
| Static GIF | `.gif` | `image/gif` | ✅ | Single-frame GIFs; for multi-frame GIFs see [Animations](#animations) |
| WebP | `.webp` | `image/webp` | ✅ | For animated WebP see [Animations](#animations) |
| AVIF | `.avif` | `image/avif` | ✅ | For multi-frame AVIF see [Animations](#animations) |
| JPEG XL | `.jxl` | `image/jxl` | ✅ | For multi-frame JPEG XL see [Animations](#animations) |
| Bitmap | `.bmp` | `image/bmp` | ✅ | |
| HEIC | `.heic` | `image/heic` | ✅ | For multi-frame HEIC see [Animations](#animations) |
| HEIF | `.heif` | `image/heif` | ✅ | For multi-frame HEIF see [Animations](#animations) |
| Icon | `.ico` | `image/x-icon` | ✅ | Decodes highest-resolution icon |
| QOI | `.qoi` | `image/qoi` | ✅ | |
| TIFF | `.tiff` | `image/tiff` | ✅ | Multi-page TIFFs are handled as [Animations](#animations) |

---

## Animations

Animated formats require **`[video] enabled = true`** in your config.  
When disabled, multi-frame files are skipped/rejected.

> [!NOTE]
> Videos/Animations are generally expected to work but I did not test most MIME types here and in general didn't test many video/animated files since my Hydrus library is rather tiny compared to what some other users have amassed over time.  
> And to be honest I didn't want spend the effort of finding a bunch of real-world files for testing.

| Filetype | Extension | MIME Type | Supported | Notes |
| --- | --- | --- | :---: | --- |
| Animated GIF | `.gif` | `image/gif` | ✅ | |
| APNG | `.apng` | `image/apng` | ✅ | |
| Animated WebP | `.webp` | `image/webp` | ✅ | |
| AVIF Sequence | `.avifs` | `image/avif-sequence` | ✅ | |
| HEIC Sequence | `.heics` | `image/heic-sequence` | ⚠️ | Supported via `pillow-heif`; less tested on real-world samples |
| HEIF Sequence | `.heifs` | `image/heif-sequence` | ⚠️ | Supported via `pillow-heif`; less tested on real-world samples |
| Multi-page TIFF | `.tiff` | `image/tiff` | ✅ | |
| Pixiv Ugoira | `.zip` | `application/zip` | ❌ | Not supported, but maybe soon™ |

---

## Video

All video formats require **`[video] enabled = true`**. They are decoded via PyAV / FFmpeg.  
HyVis accepts any `video/*` MIME type - though below are only the MIME types mentioned that are also listed here <https://hydrusnetwork.github.io/hydrus/filetypes.html#video>.

> [!NOTE]
> Videos/Animations are generally expected to work but I did not test most MIME types here and in general didn't test many video/animated files since my Hydrus library is rather tiny compared to what some other users have amassed over time.  

| Filetype | Extension | MIME Type | Supported | Notes |
| --- | --- | --- | :---: | --- |
| MP4 | `.mp4` | `video/mp4` | ✅ | |
| WebM | `.webm` | `video/webm` | ✅ | |
| Matroska | `.mkv` | `video/x-matroska` | ✅ | |
| AVI | `.avi` | `video/x-msvideo` | ✅ | |
| FLV | `.flv` | `video/x-flv` | ✅ | |
| QuickTime | `.mov` | `video/quicktime` | ✅ | |
| MPEG | `.mpeg` | `video/mpeg` | ✅ | |
| OGV | `.ogv` | `video/ogg` | ✅ | |
| RealVideo | `.rm` | `video/vnd.rn-realvideo` | ⚠️ | Older streams may have irregular timestamps(?) |
| WMV | `.wmv` | `video/x-ms-wmv` | ✅ | |

---

## Unsupported File Types

The following file types are **not supported** and are rejected during preflight:

- **Audio:** `.mp3`, `.ogg`, `.flac`, `.m4a`, `.wav`, `.wv`, `.wma`, `.tta`, `.ra`, audio-only `.mkv`/`.mp4`
  - Will not be supported until there is a model for classifying (tagging) audio
- **Documents & Applications:** `.pdf`, `.swf`, `.epub`, `.djvu`, `.doc`/`.docx`, `.xls`/`.xlsx`, `.ppt`/`.pptx`, `.rtf`
  - Unlikely to ever be supported. Some more, some less? I can imagine PDF or such in a possibly non-existent distant future
- **Image Project Files:** `.psd`, `.kra`, `.ora`, `.clip`, `.procreate`, `.sai2`, `.svg`, `.xcf`
  - Some may be supported soon™ for those that Hydrus knows how to display
- **Archives:** `.cbz`, `.zip`, `.7z`, `.rar`, `.gz`
  - Support for .cbz may be worth it; otherwise no I think (besides Ugoira which is .zip)
