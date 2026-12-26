#!/usr/bin/env python3
"""Лёгкий NumPy-инференс бинарного детектора «Джарвис / не Джарвис».

Модель обучается в jarvis_wake_train.py и экспортируется в два файла:

  model.json   — параметры окна, mean/std признаков, порог и метрики;
  weights.npz  — свёрточные слои с уже сложенным BatchNorm и fc-слой.

Здесь нет torch/onnx: только numpy. Это важно для живого ассистента, где
проверка кандидата должна занимать миллисекунды и не тянуть лишние пакеты.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

import jarvis_wake_common as wc


class WakeModel:
    """Загруженная модель и её порог.

    score(audio) возвращает максимум по скользящим окнам. Для кандидата
    Vosk (буфер ~2.5 с) это устойчивее, чем оценивать только последнюю
    секунду: имя могло начаться до срабатывания частичного результата.
    """

    def __init__(self, path: str | Path):
        p = Path(path).expanduser()
        if p.is_dir():
            meta_path = p / "model.json"
            weights_path = p / "weights.npz"
        elif p.suffix == ".json":
            meta_path = p
            weights_path = p.parent / "weights.npz"
        elif p.suffix == ".npz":
            weights_path = p
            meta_path = p.parent / "model.json"
        else:
            meta_path = p / "model.json"
            weights_path = p / "weights.npz"
        if not meta_path.is_file():
            raise FileNotFoundError(f"нет model.json: {meta_path}")
        if not weights_path.is_file():
            raise FileNotFoundError(f"нет weights.npz: {weights_path}")
        self.meta = json.loads(meta_path.read_text(encoding="utf-8"))
        self.dir = meta_path.parent
        self.threshold = float(self.meta.get("threshold", 0.5))
        self.reject_below = float(self.meta.get(
            "reject_below", max(0.02, self.threshold - 0.18)))
        self.mean = np.asarray(self.meta.get("feature_mean", []),
                               dtype=np.float32)
        self.std = np.asarray(self.meta.get("feature_std", []),
                              dtype=np.float32)
        if self.mean.size and (self.mean.size != wc.N_MELS
                               or self.std.size != wc.N_MELS):
            raise ValueError("feature_mean/feature_std не совпадают с n_mels")
        self.channels = [int(c) for c in self.meta.get(
            "channels", [16, 32, 64, 96])]
        with np.load(weights_path) as z:
            self.weights = {k: z[k].astype(np.float32) for k in z.files}
        self._check_weights()
        self.window_sec = float(self.meta.get("window_sec", wc.WINDOW_SEC))
        self.hop_sec = float(self.meta.get("inference_hop_sec", 0.20))

    def _check_weights(self) -> None:
        need = []
        for i in range(1, len(self.channels) + 1):
            need += [f"conv{i}_w", f"conv{i}_b"]
        need += ["fc_w", "fc_b"]
        missing = [n for n in need if n not in self.weights]
        if missing:
            raise ValueError(f"в weights.npz нет слоёв: {', '.join(missing)}")

    def _conv3x3(self, x: np.ndarray, w: np.ndarray, b: np.ndarray) -> np.ndarray:
        # x: (B, C, H, W), w: (O, C, 3, 3)
        xp = np.pad(x, ((0, 0), (0, 0), (1, 1), (1, 1)))
        windows = np.lib.stride_tricks.sliding_window_view(
            xp, (3, 3), axis=(2, 3))       # (B,C,H,W,3,3)
        y = np.einsum("bchwkl,ockl->bohw", windows, w, optimize=True)
        y += b[None, :, None, None]
        return np.maximum(y, 0.0, out=y)

    @staticmethod
    def _maxpool2(x: np.ndarray) -> np.ndarray:
        b, c, h, w = x.shape
        h2, w2 = h // 2, w // 2
        if h2 == 0 or w2 == 0:
            return x
        x = x[:, :, :h2 * 2, :w2 * 2]
        return x.reshape(b, c, h2, 2, w2, 2).max(axis=(3, 5))

    def _forward(self, feat: np.ndarray) -> np.ndarray:
        """feat: (B,1,n_mels,frames) -> вероятности (B,)."""
        x = np.asarray(feat, dtype=np.float32)
        if x.ndim == 3:
            # (batch, n_mels, frames) -> (batch, 1, n_mels, frames)
            x = x[:, None, :, :]
        for i in range(1, len(self.channels) + 1):
            x = self._conv3x3(
                x, self.weights[f"conv{i}_w"], self.weights[f"conv{i}_b"])
            if i < len(self.channels):
                x = self._maxpool2(x)
        pooled = x.mean(axis=(2, 3))             # (B, C)
        logits = (pooled @ self.weights["fc_w"][0]
                  + float(self.weights["fc_b"][0]))
        # sigmoid без переполнения
        out = np.empty_like(logits, dtype=np.float32)
        pos = logits >= 0
        out[pos] = 1.0 / (1.0 + np.exp(-logits[pos]))
        exp = np.exp(logits[~pos])
        out[~pos] = exp / (1.0 + exp)
        return out.astype(np.float32, copy=False)

    def score_window(self, audio: np.ndarray) -> float:
        feat = wc.feature_window(audio, self.mean, self.std)
        return float(self._forward(feat)[0])

    def score_windows(self, audio: np.ndarray) -> list[float]:
        wins = wc.sliding_windows(audio, self.window_sec, self.hop_sec)
        if not wins:
            return [0.0]
        # Тишина/шумовой пол не должны становиться «Джарвисом» только из-за
        # смещения сети на постоянной mel-картинке. В живом тракте кандидат
        # Vosk обычно уже означает речь, но окно может быть пустым.
        valid = [w for w in wins if wc.window_has_energy(w)]
        if not valid:
            return [0.0 for _ in wins]
        feats = np.stack([
            wc.feature_window(w, self.mean, self.std)[0] for w in valid
        ], axis=0)[:, None, :, :]
        scored = [float(v) for v in self._forward(feats)]
        out: list[float] = []
        j = 0
        for w in wins:
            if wc.window_has_energy(w):
                out.append(scored[j])
                j += 1
            else:
                out.append(0.0)
        return out

    def score(self, audio: np.ndarray) -> float:
        return max(self.score_windows(audio))

    def is_wake(self, audio: np.ndarray,
                threshold: float | None = None) -> bool:
        return self.score(audio) >= (self.threshold if threshold is None
                                     else float(threshold))

    def decision(self, audio: np.ndarray) -> str:
        """accept / reject / ambiguous — удобно для мягкого каскада."""
        s = self.score(audio)
        if s >= self.threshold:
            return "accept"
        if s <= self.reject_below:
            return "reject"
        return "ambiguous"

    def score_file(self, path: str | Path) -> float:
        return self.score(wc.load_audio(path))

    def _param_count(self) -> int:
        total = 0
        prev = 1
        for c in self.channels:
            total += c * prev * 9 + c
            prev = c
        total += prev + 1
        return int(total)

    def describe(self) -> str:
        return (f"wake-модель {self.dir.name}: порог {self.threshold:.3f}, "
                f"reject<{self.reject_below:.3f}, "
                f"окно {self.window_sec:.2f} с, "
                f"параметров ~{self._param_count():,}")


def load_model(path: str | Path) -> WakeModel:
    return WakeModel(path)


# Совместимость с возможным вызовом из voice.py.
def available(path: str | Path | None) -> bool:
    if not path:
        return False
    try:
        WakeModel(path)
        return True
    except Exception:                             # noqa: BLE001
        return False


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Проверить wake-модель на файлах")
    p.add_argument("--model", default=str(wc.model_root()),
                   help="каталог модели или model.json")
    p.add_argument("--threshold", type=float, default=None,
                   help="переопределить порог из model.json")
    p.add_argument("files", nargs="+", help="аудиофайлы")
    args = p.parse_args(argv)
    try:
        model = load_model(args.model)
    except Exception as e:                        # noqa: BLE001
        print(f"Ошибка загрузки модели: {e}", file=sys.stderr)
        return 1
    print(model.describe())
    for name in args.files:
        try:
            score = model.score_file(name)
        except Exception as e:                    # noqa: BLE001
            print(f"{name}: ошибка {e}", file=sys.stderr)
            continue
        verdict = "ДА" if score >= (args.threshold or model.threshold) else "нет"
        print(f"{score:.4f}  {verdict:3s}  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
