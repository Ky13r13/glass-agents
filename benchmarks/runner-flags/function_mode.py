"""Experimental Ollama interface. The model chooses which function to replace."""
import ast
import json
from agentctl.common import UserError, write_json
from agentctl.local import Ollama


def generate(out, cfg, model, issue, name, source, plain):
    system = ("Diagnose the reported bug. Explain the cause briefly, select one top-level function and "
              "return its complete corrected Python definition starting with def. No markdown. "
              "Preserve the API and unrelated behavior. Use only the standard library.")
    fields = ["diagnosis", "function_name", "corrected_function"]
    schema = dict(type="object", required=fields, additionalProperties=False,
                  properties={key: {"type": "string"} for key in fields})
    payload = dict(model=model, stream=False, format=schema,
                   messages=[dict(role="system", content=system), dict(role="user", content=issue+"\n"+source)],
                   options=dict(temperature=0, num_ctx=cfg["local_num_ctx"], num_predict=cfg["local_num_predict"]))
    if plain:
        del payload["format"]
        payload["messages"][0]["content"] = (
            "Debug the code. Trace the failing example through the functions. Give a one-sentence "
            "diagnosis then one complete replacement function in a single fenced python code block. "
            "Preserve the API and unrelated behavior. Use only the Python standard library.")
    write_json(out / "prompt.json", payload)
    api = Ollama(cfg)
    response = api.request("/api/chat", payload, timeout=180)
    write_json(out / "response.json", response)
    if response.get("done_reason") != "stop":
        raise UserError("Incomplete function response")
    content = response["message"]["content"]
    if plain:
        blocks = content.split("```")
        if len(blocks) != 3:
            raise UserError("Expected a single fenced code block")
        code = blocks[1].removeprefix("python").strip()
        body = ast.parse(code).body
        if len(body) != 1 or not isinstance(body[0], ast.FunctionDef):
            raise UserError("Expected exactly one function")
        answer = dict(function_name=body[0].name, corrected_function=code)
    else:
        answer = json.loads(content)
    functions = {node.name: node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)}
    target = functions.get(answer["function_name"])
    if target is None:
        raise UserError("Unknown function")
    return [dict(path=name, find=ast.get_source_segment(source, target),
                 replace=answer["corrected_function"].rstrip())], api.usage(response)
