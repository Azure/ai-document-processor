"""Export person-approved documents to an ignored folder for human inspection."""
import json
from pathlib import Path
import re
import sys
from reviewTestSupport import parser, clients, save, utc


def export(api, storage, destination):
    destination.mkdir(parents=True, exist_ok=True)
    report = {'utc': utc(), 'pairs': [], 'failed': []}
    for record in api.records('completed'):
        if record.get('released_by') != 'person' or not record.get('approvals'):
            continue
        identifier = record['id']
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', identifier):
            raise ValueError('Invalid case identifier')
        try:
            suffix = Path(record['document_name']).suffix.lower()
            if suffix not in ('.pdf', '.png', '.jpg', '.jpeg', '.docx'):
                raise ValueError('Source format is not supported by the golden evaluator')
            source = api.request('GET', f'reviews/{identifier}/document')
            if source.status_code != 200:
                raise RuntimeError('Source download returned HTTP ' + str(source.status_code))
            answer = storage.get_blob_client(record['gold_container'], record['gold_path']).download_blob().readall()
            parsed = json.loads(answer)
            # Case IDs isolate filenames. Interrupted pairs are reported, never added to the golden set.
            (destination / (identifier + suffix)).write_bytes(source.content)
            (destination / (identifier + '.expected.json')).write_text(json.dumps(parsed, indent=2) + '\n', encoding='utf-8')
            report['pairs'].append({'case_id': identifier, 'document': identifier + suffix})
        except Exception as error:
            report['failed'].append({'case_id': identifier, 'error': type(error).__name__ + ': ' + str(error)})
        save(destination / 'export-report.json', report)
    save(destination / 'export-report.json', report)
    print(json.dumps(report, indent=2))
    return 2 if report['failed'] else 0


if __name__ == '__main__':
    options = parser(__doc__)
    options.add_argument('--output', type=Path, default=Path('reviewed-candidates'),
                         help='Output folder (default reviewed-candidates, ignored by Git)')
    args = options.parse_args()
    try:
        sys.exit(export(*clients(args), args.output))
    except Exception as error:
        print(f'Export incomplete: {type(error).__name__}: {error}', file=sys.stderr)
        sys.exit(2)
