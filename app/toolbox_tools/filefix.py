"""Quick file fixes: shrink, resize, convert and batch-rename files (app/filefix.py)."""
import toolbox

ACTIONS = ("shrink", "resize", "convert", "rename", "pdf", "combine")


def _open(cfg: dict, action: str) -> dict:
    import filefix
    if action in ACTIONS:
        filefix.preselect(action)
    return {"ok": True, "page": "filefix"}


toolbox.register(toolbox.Tool(
    id="filefix", name="Quick file fixes",
    summary="Shrink, resize and convert pictures, videos and PDFs, and rename files in bulk with AI names.",
    mac_hotkey="off", win_hotkey="off", page="filefix", opener=_open, order=70,
    commands=(
        toolbox.Command("filefix.open", "Quick file fixes", ("file", "fix", "tools"), action="open"),
        toolbox.Command("filefix.shrink", "Shrink files", ("compress", "smaller", "reduce", "size", "optimize", "image",
                                                           "video", "pdf"), action="shrink"),
        toolbox.Command("filefix.resize", "Resize pictures", ("scale", "dimensions", "image", "photo"), action="resize"),
        toolbox.Command("filefix.convert", "Convert files", ("heic", "jpg", "png", "webp", "mp4", "gif", "format"),
                        action="convert"),
        toolbox.Command("filefix.rename", "Rename files in bulk", ("batch", "rename", "ai", "names"), action="rename"),
        toolbox.Command("filefix.pdf", "Make a PDF from pictures", ("images", "scan", "pdf"), action="pdf"),
        toolbox.Command("filefix.combine", "Combine PDFs", ("merge", "join", "pdf"), action="combine"),
    ),
))
