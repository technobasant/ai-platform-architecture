"""Prompts of pipeline p6, built by the functions the evaluation used (eval/pipeline.py), not by a copy of them.

P6 of the study: the zero-shot prompt plus 3 BM25-retrieved examples from data/v3/train.jsonl, and up to 3 repair turns
(kaggle/eval_v6/run_local.sh `eval.pipeline --shots 3 --train-split v3/train`; repairs default to 3). The guard differs
from the evaluation runner in two stated ways: the schema block holds the guard's own top-k tables (the runner shows the
whole schema), and the model is called over HTTP while Trino is reached by the guard's async client.

eval.pipeline is imported when a P6Prompts is built, so the default `single` pipeline never loads it.
"""

from sqlgen.common import TOKENIZER_PATH, count_tokens
from sqlgen.shots import load_pool

SHOTS = 3  # retrieved examples in the first turn (eval.pipeline --shots 3)


class P6Prompts:
    def __init__(self, ddl, retrieval_file, shots_n=SHOTS, train=None):
        try:
            from eval import pipeline as ev
            from sqlgen import prompt as sp
        except ImportError as e:  # the eval modules are copied into the image; this is a broken install
            raise RuntimeError(f"pipeline p6 imports eval.pipeline: {e}") from e
        try:
            count_tokens("warm-up")  # the token cap on the examples and the context check need the tokenizer
        except Exception as e:
            raise RuntimeError(
                f"pipeline p6 needs the tokenizer at {TOKENIZER_PATH} (set SLM_TOKENIZER): {e}"
            ) from e
        try:
            self.train = (
                train if train is not None else load_pool(retrieval_file)
            )  # `train`: rows injected by tests
        except OSError as e:
            raise RuntimeError(
                f"cannot read the retrieval file {retrieval_file!r} (SQLGUARD_RETRIEVAL_FILE): {e}"
            ) from e
        self._ev, self._sp = ev, sp
        self.ddl, self.shots_n = ddl, shots_n
        self.index = ev.build_index(self.train)  # BM25 statistics per schema, built once at startup
        for schema in ddl:
            if schema not in self.index:
                raise ValueError(f"the retrieval file has no rows for schema {schema!r}")

    def record(self, schema, question, shown_ddl):
        """The record the evaluation functions read. id and template_id are None: nothing in the pool is the question."""
        return {"id": None, "template_id": None, "schema": schema, "question": question, "ddl": shown_ddl}

    def first_turn(self, schema, question, shown_ddl):
        """(messages, record, example ids)."""
        rec = self.record(schema, question, shown_ddl)
        msgs, shot_ids = self._ev.first_turn_messages(rec, self.shots_n, self.train, self.index, self.ddl)
        return msgs, rec, shot_ids

    def repair_after_explain(self, msgs, reply, err_name, err_message, rec):
        """The repair turn eval.pipeline.run_greedy sends after EXPLAIN rejected a reply (with the name hint, if any)."""
        hint = self._ev.hint_names(err_name, err_message, rec, self.ddl)
        return self._sp.repair_messages(msgs, reply, err_name, err_message, hint)

    def repair_no_sql(self, msgs, reply):
        """The repair turn for a reply that holds no SQL."""
        return self._sp.nosql_repair_messages(msgs, reply)

    def fits(self, msgs, max_new_tokens, context_tokens):
        """False when the next turn plus the reply would not fit the context (eval.pipeline's own check and margin)."""
        if context_tokens <= 0:
            return True
        return self._sp.message_tokens(msgs) + max_new_tokens + self._ev.CTX_MARGIN <= context_tokens
