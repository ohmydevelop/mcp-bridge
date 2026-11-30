"""Codex proposer for synthetic replay inputs. Reads evidence JSON, writes only a test input."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

def main():
    evidence = json.load(sys.stdin)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        schema = {"type":"object","properties":{"input_json":{"type":"string"}},
                  "required":["input_json"],"additionalProperties":False}
        (root/"schema.json").write_text(json.dumps(schema))
        prompt = ("Use only this evidence. Propose one distinct synthetic input of the same shape that "
                  "exhibits the observed fault. Keep card totals consistent with items, and change issue IDs "
                  "and titles consistently across cards. Return only the serialized input in input_json. "
                  "Provide no expected result, commands or code.\n"+json.dumps(evidence,ensure_ascii=False))
        subprocess.run([sys.argv[1] if len(sys.argv)>1 else "codex","exec","--ephemeral","--ignore-user-config",
                        "--skip-git-repo-check","-s","read-only","-C",str(root),
                        "--output-schema",str(root/"schema.json"),"-o",str(root/"result.json"),"-"],
                       input=prompt,text=True,check=True,timeout=150,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        result=json.loads((root/"result.json").read_text())
        print(json.dumps(json.loads(result["input_json"])))

if __name__=="__main__":
    main()
