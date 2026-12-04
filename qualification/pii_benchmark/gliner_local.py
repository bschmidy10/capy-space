"""Token-level GLiNER ONNX adapter for the pinned Small PII export only."""
import json
import os
from pathlib import Path
import re
import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

LABELS = ["name", "email address", "phone number", "location address", "dob", "ssn",
          "medical record number", "credit card", "bank account", "personal identifier",
          "password", "access token", "ip address", "internal url", "client organization",
          "confidential project name"]
THRESHOLD = 0.3


class Detector:
    def __init__(self, folder, ep="cpu", profile=None):
        config = json.loads((folder / "gliner_config.json").read_text())
        if config["span_mode"] != "token_level" or config["subtoken_pooling"] != "first":
            raise ValueError("Unexpected GLiNER graph configuration")
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.no_truncation()
        self.prefix = [part for label in LABELS for part in (config["ent_token"], label)] + [config["sep_token"]]
        if self.tokenizer.token_to_id(config["ent_token"]) != config["class_token_index"]:
            raise ValueError("Tokenizer class marker does not match graph configuration")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        options.inter_op_num_threads = 1
        options.log_severity_level = 3
        if profile:
            options.enable_profiling = True
            options.profile_file_prefix = str(profile)
        providers = ["CPUExecutionProvider"]
        if ep == "qnn":
            import onnxruntime_qnn as qnn
            self.dll_directory = os.add_dll_directory(qnn.LIB_DIR_FULL_PATH)
            ort.register_execution_provider_library(qnn.get_ep_name(), qnn.get_library_path())
            npus = [d for d in ort.get_ep_devices()
                    if d.ep_name == qnn.get_ep_name() and d.device.type == ort.OrtHardwareDeviceType.NPU]
            if not npus:
                raise RuntimeError("No QNN NPU device")
            options.add_provider_for_devices(npus[:1], {"backend_path": qnn.get_qnn_htp_path()})
            providers = None
        self.session = ort.InferenceSession(str(folder / "onnx/model_quint8.onnx"), options, providers=providers)
        self.session.disable_fallback()

    def __call__(self, text):
        words = list(re.finditer(r"\w+(?:[-_]\w+)*|\S", text))
        encoded = self.tokenizer.encode(self.prefix + [w[0] for w in words], is_pretokenized=True)
        ids = encoded.word_ids
        mask = [word - len(self.prefix) + 1 if word is not None and word >= len(self.prefix)
                and word != ids[i - 1] else 0 for i, word in enumerate(ids)]
        if sum(v > 0 for v in mask) != len(words):
            raise ValueError("Word alignment failed")
        feed = {key: np.array([value], dtype=np.int64) for key, value in
                (("input_ids", encoded.ids), ("attention_mask", encoded.attention_mask),
                 ("words_mask", mask), ("text_lengths", [len(words)]))}
        logits, = self.session.run(["logits"], feed)
        if logits.shape != (1, len(words), len(LABELS), 3):
            raise ValueError(f"Unexpected GLiNER output {logits.shape}")
        probabilities = 1 / (1 + np.exp(-np.clip(logits[0], -80, 80)))
        starts, ends, inside = np.moveaxis(probabilities, -1, 0)
        candidates = []
        for start, label in zip(*np.where(starts > THRESHOLD)):
            for end in np.flatnonzero(ends[start:, label] > THRESHOLD) + start:
                score = min(starts[start, label], ends[end, label], inside[start:end + 1, label].min())
                if score >= THRESHOLD:
                    candidates.append((float(score), words[start].start(), words[end].end(), LABELS[label]))
        spans = []
        for score, left, right, label in sorted(candidates, reverse=True):
            if not any(left < b and right > a for a, b, _ in spans):
                spans.append((left, right, label))
        return spans
