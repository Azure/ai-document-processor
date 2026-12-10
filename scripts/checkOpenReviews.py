"""Count all open review records across API continuation pages before deployment."""
import argparse
import json
import os
from reviewClient import ReviewClient, open_cases, verify_cli


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--url', default=os.getenv('REVIEW_URL'), required=not bool(os.getenv('REVIEW_URL')))
    p.add_argument('--tenant', required=True)
    p.add_argument('--subscription', required=True)
    p.add_argument('--timeout-seconds', type=int, default=300)
    args = p.parse_args()
    verify_cli(args.tenant, args.subscription)
    print(json.dumps(open_cases(ReviewClient(args.url, args.timeout_seconds)), indent=2))


if __name__ == '__main__':
    main()
