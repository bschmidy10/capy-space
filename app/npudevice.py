"""Discover the shared Qualcomm ONNX provider once across media tools."""
import threading

_lock = threading.Lock()


def devices(ort):
    try:
        import onnxruntime_qnn as qnn
    except (ImportError, OSError):
        return []
    with _lock:
        name = qnn.get_ep_name()

        def available():
            return [d for d in ort.get_ep_devices() if d.ep_name == name and "NPU" in str(d.device.type)]

        try:
            existing = available()
            if existing:
                return existing
            ort.register_execution_provider_library(name, qnn.get_library_path())
            return available()
        except (AttributeError, RuntimeError, OSError, ValueError):
            return []
