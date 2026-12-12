"""Translate model discovery metadata into provider-specific inference controls."""
import re


COMMON = ["low", "medium", "high"]


def advertised(values, allowed=None):
    if isinstance(values, dict):
        if values.get("supported") is False:
            return []
        values = values.get("enum", values.get("values"))
    if not isinstance(values, list):
        return []
    result = []
    for item in values:
        value = item.get("effort", item.get("value")) if isinstance(item, dict) else item
        if isinstance(value, str) and re.fullmatch(r"[a-zA-Z][\w-]{0,31}", value):
            value = value.lower()
            if (allowed is None or value in allowed) and value not in result:
                result.append(value)
    return result


def control(fmt, model, row):
    caps = row.get("capabilities")
    caps = caps if isinstance(caps, dict) else {}
    if fmt == "ollama":
        thinking = row.get("thinking")
        if isinstance(thinking, dict) and isinstance(thinking.get("values"), list):
            levels = []
            for value in thinking["values"]:
                if isinstance(value, bool):
                    levels.append("@on" if value else "@off")
                elif isinstance(value, str) and re.fullmatch(r"[\w][-\w ]{0,31}", value):
                    levels.append(value)
            return ("think", list(dict.fromkeys(levels)) if set(levels) != {"@off"} else [])
        if isinstance(row.get("capabilities"), list) and "thinking" in row["capabilities"]:
            return ("think", COMMON if model.split(":")[0].split("/")[-1] == "gpt-oss" else ["@on", "@off"])
        return ("", [])
    if fmt == "anthropic":
        effort = caps.get("effort")
        if not isinstance(effort, dict) or effort.get("supported") is False:
            return ("", [])
        levels = [k for k in (*COMMON, "xhigh", "max")
                  if effort.get(k) is True or (isinstance(effort.get(k), dict) and effort[k].get("supported") is True)]
        thinking = caps.get("thinking")
        types = thinking.get("types") if isinstance(thinking, dict) else None
        adaptive = types.get("adaptive") if isinstance(types, dict) else None
        return ("adaptive" if isinstance(adaptive, dict) and adaptive.get("supported") is True else "effort", levels)
    if fmt == "gemini":
        if row.get("thinking") is False:
            return ("", [])
        if "supportedThinkingLevels" in row:
            return ("level", advertised(row["supportedThinkingLevels"], ("minimal", *COMMON, "xhigh")))
        if model in ("gemini-4-carbon", "gemini-4-argon", "gemini-3.8-flash"):
            return ("level", COMMON)
        if model in ("gemini-4-neon", "gemini-4-hydrogen"):
            return ("level", [*COMMON, "xhigh"])
        if model in ("gemini-3.6-flash", "gemini-3.5-flash-lite"):
            return ("level", ["minimal", *COMMON])
        if re.fullmatch(r"gemini-2\.5-(?:pro|flash|flash-lite)(?:-preview-[\w.-]+)?", model):
            return ("budget", COMMON)
        if re.fullmatch(r"gemini-3-pro(?:-preview)?", model):
            return ("level", ["low", "high"])
        if re.fullmatch(r"gemini-3\.1-pro(?:-preview)?", model):
            return ("level", COMMON)
        if re.fullmatch(r"gemini-3(?:\.1)?-flash(?:-lite)?(?:-preview)?", model):
            return ("level", ["minimal", *COMMON])
        return ("", [])
    for source in (row, caps):
        for key in ("supported_reasoning_efforts", "reasoning_effort_levels", "reasoning_efforts", "supported_reasoning_levels", "reasoning_effort"):
            if isinstance(source.get(key), (list, dict)):
                return ("effort", advertised(source[key]))
        reasoning = source.get("reasoning")
        if reasoning is False or (isinstance(reasoning, dict) and reasoning.get("supported") is False):
            return ("", [])
        if isinstance(reasoning, dict) and isinstance(reasoning.get("effort"), (list, dict)):
            return ("effort", advertised(reasoning["effort"]))
    supported = row.get("supported_parameters")
    if isinstance(supported, list) and "reasoning" not in supported and "reasoning_effort" not in supported:
        return ("", [])
    # The standard OpenAI model list often publishes only the ID. Exclude chat,
    # pro and other variants with different controls from these known families.
    name = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model.removeprefix("openai/"))
    if name in ("o1", "o3", "o3-mini", "o4-mini"):
        return ("effort", COMMON)
    if name in ("gpt-5", "gpt-5-mini", "gpt-5-nano"):
        return ("effort", ["minimal", *COMMON])
    if name == "gpt-5.1":
        return ("effort", ["none", *COMMON])
    if name in ("gpt-5.2", "gpt-5.4", "gpt-5.5"):
        return ("effort", ["none", *COMMON, "xhigh"])
    if name in ("gpt-5.6", "gpt-5.6-sol", "gpt-6-sol"):
        return ("effort", ["none", *COMMON, "xhigh", "max"])
    if re.fullmatch(r"gpt-6(?:\.[12])?-(?:astra|sol)", name):
        return ("effort", COMMON)
    return ("", [])


def request_fields(profile):
    level = profile.get("effort")
    if not level:
        return {}
    fmt = profile["format"]
    if fmt == "responses":
        return {"reasoning": {"effort": level}}
    if fmt == "chat":
        if profile.get("effort_mode") == "deepseek" and level == "none":
            return {"thinking": {"type": "disabled"}}
        return {"reasoning_effort": level}
    if fmt == "anthropic":
        fields = {"output_config": {"effort": level}}
        if profile["effort_mode"] == "adaptive":
            fields["thinking"] = {"type": "adaptive"}
        return fields
    if fmt == "gemini":
        config = ({"thinkingBudget": {"none": 0, "minimal": 128, "low": 1024, "medium": 4096, "high": 8192}[level]}
                  if profile["effort_mode"] == "budget" else {"thinkingLevel": level.upper()})
        return {"generationConfig": {"thinkingConfig": config}}
    return {"think": {"@on": True, "@off": False}.get(level, level)}
