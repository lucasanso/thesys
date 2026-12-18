import numpy as np

from thesys import model_batches, retrieval
from thesys.model_batches import FixedShapeSession


class RecordingSession:
    """Stands in for an ONNX session: records input shapes and echoes per-token outputs."""

    def __init__(self):
        self.shapes = []

    def run(self, output_names, feed, *args, **kwargs):
        ids = feed["input_ids"]
        self.shapes.append(ids.shape)
        hidden = ids[..., None].astype(np.float32).repeat(3, axis=2)
        return [hidden, ids[:, :1].astype(np.float32)]


def feed(rows, length):
    ids = np.arange(1, rows * length + 1, dtype=np.int64).reshape(rows, length)
    return {"input_ids": ids, "attention_mask": np.ones_like(ids)}


def test_every_call_uses_the_single_fixed_shape():
    inner = RecordingSession()
    session = FixedShapeSession(inner, batch=8, lengths=(1024,))
    for rows, length in ((2, 17), (5, 300), (1, 1024)):
        hidden, score = session.run(None, feed(rows, length))
        assert hidden.shape == (rows, length, 3)
        assert score.shape == (rows, 1)
    assert set(inner.shapes) == {(8, 1024)}


def test_padding_keeps_real_tokens_and_masks_the_rest():
    inner = RecordingSession()
    captured = {}
    original = inner.run

    def run(names, padded, *args, **kwargs):
        captured.update(padded)
        return original(names, padded, *args, **kwargs)

    inner.run = run
    source = feed(2, 10)
    hidden, _ = FixedShapeSession(inner, batch=8, lengths=(64,)).run(None, source)
    assert np.array_equal(captured["input_ids"][:2, :10], source["input_ids"])
    assert captured["attention_mask"][:2, 10:].sum() == 0
    assert np.array_equal(hidden[..., 0], source["input_ids"].astype(np.float32))


def test_longer_inputs_are_truncated_and_large_batches_split():
    inner = RecordingSession()
    hidden, score = FixedShapeSession(inner, batch=8, lengths=(512, 1024)).run(None, feed(19, 1500))
    assert hidden.shape == (19, 1024, 3) and score.shape == (19, 1)
    assert set(inner.shapes) == {(8, 1024)} and len(inner.shapes) == 3


class Tokens:
    def encode(self, text):
        return type("Encoding", (), {"ids": text.split()})()


class Encoder:
    model = type("Model", (), {"tokenizer": Tokens()})()


def test_passage_is_kept_whole_when_context_exceeds_the_budget(monkeypatch):
    monkeypatch.setattr(model_batches, "token_budget", lambda: 6)
    row = ("id", "doc", 1, "Resultados", 0, 10, "a b c d")
    short = ("id2", "doc", 1, "Resultados", 0, 10, "e f")
    texts = retrieval.fit_token_budget(Encoder(), [row, short], ["titulo autores contexto a b c d depois", "x e f"])
    assert texts == ["Resultados\na b c d", "x e f"]


def test_no_budget_on_cpu_leaves_texts_untouched(monkeypatch):
    monkeypatch.setattr(model_batches, "token_budget", lambda: None)
    texts = ["um texto bem longo " * 50]
    assert retrieval.fit_token_budget(Encoder(), [("i", "d", 1, "s", 0, 1, "x")], texts) == texts


def test_chat_number_check_accepts_quantities_with_their_source_text():
    from thesys.chat_grounding import numbers_in
    found = numbers_in("A prevalência de sarcopenia foi de 12% em 2023, com 30 kg de força.")
    assert ((0.12, 12.0), "%") in found
