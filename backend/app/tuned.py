"""How the fine-tuned answer model is spoken to. Training and the site share this file, so the two can never drift apart."""

ANSWER = ("Answer the question using only these extracts from the reader's document. Use plain words. Keep amounts, dates and conditions exactly as written "
          "and never calculate. If the extracts do not answer it, reply only: The document does not say.")
SUMMARY = "In two or three plain sentences, say what this document is and what it is for."
ASK = "Write three short questions that this text answers, one per line."
UNKNOWN = "The document does not say."


def extracts(passages: list[tuple[int, str]]) -> str:
    return "\n\n".join(f"[Page {n}] {t}" for n, t in passages)


def answer_user(passages: list[tuple[int, str]], question: str) -> str:
    return f"{extracts(passages)}\n\nQuestion: {question}"


def chat(system: str, user: str) -> str:
    """The exact text the model sees, up to where its reply starts."""
    clean = lambda s: s.replace("<|", "< |")  # document text must not pose as chat markup
    return f"<|im_start|>system\n{clean(system)}<|im_end|>\n<|im_start|>user\n{clean(user)}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
