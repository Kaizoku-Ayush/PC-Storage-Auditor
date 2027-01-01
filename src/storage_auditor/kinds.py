"""File kinds by extension."""

# What kind of data a file looks like, from its extension. This is NOT a safety judgement.
KINDS = {
    "Video": ".mp4 .mkv .avi .mov .wmv .webm .m4v .flv",
    "Pictures": ".jpg .jpeg .png .gif .bmp .webp .heic .tif .tiff .svg .psd .raw .cr2 .nef .ico",
    "Audio": ".mp3 .wav .flac .m4a .aac .ogg .opus .wma",
    "Documents": ".pdf .doc .docx .ppt .pptx .xls .xlsx .txt .csv .md .rtf .odt .epub",
    "Archives": ".zip .rar .7z .tar .gz .bz2 .xz .tgz .zst .cab",
    "Installers": ".msi .msix .appx .msixbundle .appxbundle .msu .msp",
    "Programs and libraries": ".exe .dll .sys .pyd .node .so .ocx .drv",
    "Disk images": ".iso .img .vhd .vhdx .vmdk .vdi .qcow2",
    "Logs and dumps": ".log .etl .dmp .mdmp .hdmp .trace",
    "Code and web": ".py .js .ts .tsx .jsx .java .c .cpp .h .cs .go .rs .html .css .json .xml"
                    " .yml .yaml .map .ipynb .class .pyc",
    "Databases": ".db .sqlite .sqlite3 .mdb .accdb .ldb",
    "AI models and data": ".safetensors .gguf .pt .pth .onnx .bin .npy .npz .parquet",
}
KIND_OF = {ext: kind for kind, exts in reversed(KINDS.items()) for ext in exts.split()}


def by_kind(extensions: list[dict]) -> list[tuple[str, int, int]]:
    """(kind, files, bytes on disk), largest first, from per-extension totals."""
    totals = {}
    for row in extensions:
        t = totals.setdefault(KIND_OF.get(row["ext"], "Other"), [0, 0])
        t[0] += row["files"]
        t[1] += row["allocated"]
    return sorted(((k, *v) for k, v in totals.items()), key=lambda t: -t[2])
