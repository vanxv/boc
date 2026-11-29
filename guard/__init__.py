"""Jinius Guard: pre-payment invoice verification.

Payment decisions are made by deterministic rules (guard.risk). No LLM takes part in the decision.

The same invoice and the same data always give the same level, score and explanation, so every
verdict can be reproduced and audited after the fact.
"""
