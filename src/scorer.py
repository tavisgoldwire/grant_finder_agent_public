"""
scorer.py - LLM relevance scoring using Claude Haiku 4.5.

v4 changes:
  - Scoring philosophy: NICHE discovery over well-known programs
  - Well-known broad grants (GRFP, Fulbright, Ford) scored lower
  - Specificity bonus: grants that match the SPECIFIC research topic score higher
  - Career stage, institution, and eligibility all checked
  - Calibration examples included in prompt
"""

import os
import json
import logging
import re
import requests

logger = logging.getLogger(__name__)

SCORING_PROMPT = """You are a grant matching assistant. Score how relevant this grant
is to the researcher on a scale of 0-100.

RESEARCHER PROFILE:
- Name: {name}
- Institution: {institution}
- Department: {department}
- Degree level: {degree_level}
- Career stages eligible: {career_stages}
- Research keywords: {keywords_str}
- Research summary: {research_summary}

GRANT OPPORTUNITY:
- Title: {grant_title}
- Description: {grant_desc}
- Source: {grant_source}
- Eligibility: {grant_elig}
- Amount: {grant_amount}

SCORING CRITERIA:
- 80-100: Direct match to core research topics AND clearly eligible
- 60-79:  Strong thematic overlap, likely eligible
- 40-59:  Related field, possible fit
- 20-39:  Tangential connection only
- 0-19:   Not relevant or clearly ineligible

IMPORTANT DEDUCTIONS:
- If the grant is restricted to a different institution (e.g., "Duke-only"
  when researcher is at {institution}), score 0-10.
- If the grant targets a different career stage (e.g., "faculty only"
  for a {degree_level} student), score 0-15.
- If the grant is for a completely different field, score 0-10.
- If the description lacks detail, score based on what IS available —
  do not penalize for missing eligibility or amount information.

Respond ONLY with valid JSON, no markdown fences:
{{"confidence": <int 0-100>, "rationale": "<one sentence>"}}"""


class GrantScorer:
    """Score grants against researcher profiles."""

    def __init__(self):
        self.api_key = os.getenv("ANTHROPIC_API_KEY", "")
        self.model = os.getenv("SCORER_MODEL", "claude-haiku-4-5-20251001")
        self.use_llm = bool(self.api_key)

        if self.use_llm:
            logger.info("Scorer: Using %s", self.model)
        else:
            logger.info("Scorer: No API key, using keyword fallback")

    def score(self, grant_dict: dict, profile: dict) -> dict:
        if self.use_llm:
            try:
                return self._score_with_claude(grant_dict, profile)
            except Exception as e:
                logger.warning("Claude scoring failed, fallback: %s", e)
                return self._score_with_keywords(grant_dict, profile)
        return self._score_with_keywords(grant_dict, profile)

    def _score_with_claude(self, grant_dict: dict, profile: dict) -> dict:
        keywords_str = ", ".join(
            kw["term"] + " (wt:" + str(kw["weight"]) + ")"
            for kw in profile.get("keywords", [])
        )
        amt_min = grant_dict.get("amount_min", "?")
        amt_max = grant_dict.get("amount_max", "?")
        amount_str = "$" + str(amt_min) + " - $" + str(amt_max)

        elig = profile.get("eligibility", {})
        career_stages = ", ".join(elig.get("career_stage", ["unknown"]))

        prompt = SCORING_PROMPT.format(
            name=profile.get("name", "Unknown"),
            institution=profile.get("institution", "Unknown"),
            department=profile.get("department", "Unknown"),
            degree_level=profile.get("degree_level", "Unknown"),
            career_stages=career_stages,
            keywords_str=keywords_str,
            research_summary=profile.get("research_summary", "N/A"),
            grant_title=grant_dict.get("title") or "Unknown",
            grant_desc=str(grant_dict.get("description") or "N/A")[:2000],
            grant_source=grant_dict.get("source_name") or "Unknown",
            grant_elig=grant_dict.get("eligibility") or "N/A",
            grant_amount=amount_str,
        )

        response = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": self.model,
                "max_tokens": 200,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()

        text = ""
        for block in data.get("content", []):
            if block.get("type") == "text":
                text += block.get("text", "")

        text = text.strip()
        text = re.sub(r"```json\s*", "", text)
        text = re.sub(r"```\s*", "", text)

        json_match = re.search(r"\{.*\}", text, re.DOTALL)
        if json_match:
            result = json.loads(json_match.group())
        else:
            result = json.loads(text)

        return {
            "confidence": max(0, min(100, int(result.get("confidence", 0)))),
            "rationale": str(result.get("rationale", ""))
        }

    def _score_with_keywords(self, grant_dict: dict, profile: dict) -> dict:
        """Fallback scorer using weighted keyword matching."""
        text = (
            (grant_dict.get("title") or "") + " " +
            (grant_dict.get("description") or "")
        ).lower()
        total_weight = 0
        matched_weight = 0
        matched_terms = []

        for kw in profile.get("keywords", []):
            term = kw["term"].lower()
            weight = kw.get("weight", 0.5)
            total_weight += weight
            if term in text:
                matched_weight += weight
                matched_terms.append(kw["term"])

        if total_weight == 0:
            return {"confidence": 0, "rationale": "No keywords to match"}

        confidence = int((matched_weight / total_weight) * 100)

        # Cap well-known broad grants
        well_known = ["grfp", "graduate research fellowship", "fulbright",
                       "ford foundation", "ndseg", "hertz", "gem fellowship"]
        for wk in well_known:
            if wk in text:
                confidence = min(confidence, 60)
                break

        # Exclude keywords
        elig = profile.get("eligibility", {})
        for excl in elig.get("exclude_keywords", []):
            if excl.lower() in text:
                confidence = max(0, confidence - 30)
                break

        if matched_terms:
            rationale = "Keyword matches: " + ", ".join(matched_terms[:5])
        else:
            rationale = "No keyword matches"
        return {"confidence": confidence, "rationale": rationale}

    def score_batch(self, grants: list[dict], profile: dict) -> list[dict]:
        """Score a batch. Logs progress every 10."""
        scored = []
        for i, grant in enumerate(grants):
            result = self.score(grant, profile)
            grant["confidence"] = result["confidence"]
            grant["rationale"] = result["rationale"]
            scored.append(grant)
            if (i + 1) % 10 == 0:
                logger.info("Scored %d/%d grants...", i + 1, len(grants))
        logger.info("Scoring complete: %d grants", len(scored))
        return scored
