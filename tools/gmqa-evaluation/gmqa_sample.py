"""Draw a reproducible GMQA question set. The manifest contains only IDs and questions."""
import argparse
import hashlib
import json
import random
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--qa', type=Path, required=True)
parser.add_argument('--seed', type=int, required=True)
parser.add_argument('--count', type=int, default=10)
parser.add_argument('--exclude-manifest', type=Path, action='append', default=[])
parser.add_argument('--output', type=Path, required=True)
args = parser.parse_args()
raw = args.qa.read_bytes()
fingerprint = hashlib.sha256(raw).hexdigest()
questions = {}
for item in json.loads(raw):
    key = int(item['id'])
    question = item['question_zh']
    if key in questions or not isinstance(question, str) or not question.strip():
        raise ValueError(f'Invalid question at ID {key}')
    questions[key] = question
eligible = set(questions)
for path in args.exclude_manifest:
    previous = json.loads(path.read_text(encoding='utf-8'))
    if previous['sha256'] != fingerprint:
        raise ValueError(f'Reference fingerprint differs in {path.name}')
    eligible.difference_update(int(row['id']) for row in previous['questions'])
ids = random.Random(args.seed).sample(sorted(eligible), args.count)
manifest = {'seed': args.seed, 'sha256': fingerprint,
            'selection': 'Python random.Random(seed).sample(sorted(eligible_ids), count)',
            'questions': [{'id': key, 'question': questions[key]} for key in ids]}
with args.output.open('x', encoding='utf-8') as out:
    json.dump(manifest, out, ensure_ascii=False, indent=2)
    out.write('\n')
