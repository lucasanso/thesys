"""Calculate acceptance metrics from recorded runs and researcher feedback."""
from statistics import median

from .calibration import expected_error
from .evidence import NONCONCLUSIVE
from .llm import digest, inference_identity, model


def estimate_run(conn, project, parts, mode="deep"):
    samples = conn.execute('''
        SELECT a.total, coalesce(t.active, max(0, (julianday(a.updated)-julianday(a.created))*86400)) AS seconds,
            coalesce((SELECT sum(u.cost) FROM usage u WHERE u.run=a.id AND u.project=a.project),0) AS cost
        FROM audits a JOIN audit_inference i ON i.audit=a.id LEFT JOIN audit_activity t ON t.audit=a.id
        WHERE a.project=? AND a.status='completed' AND a.model=? AND a.total>0 AND i.fingerprint=?
        AND EXISTS(SELECT 1 FROM usage u WHERE u.run=a.id AND u.project=a.project AND u.status='recorded')
        AND NOT EXISTS(SELECT 1 FROM usage u WHERE u.run=a.id AND u.project=a.project AND u.status IN ('pending','unknown'))
        AND coalesce(json_extract(a.scope,'$.mode'),'audit')=?
        ORDER BY a.updated DESC LIMIT 12
    ''', (project, model(), digest(inference_identity()), mode)).fetchall()
    count = len(samples)
    if not count:
        return {'parts': parts, 'sample': 0, 'cost_usd': None, 'seconds': None}
    return {'parts': parts, 'sample': count, 'cost_usd': round(parts * median(row['cost'] / row['total'] for row in samples), 8),
            'seconds': round(parts * median(row['seconds'] / row['total'] for row in samples))}


def rate(part, total):
    return part / total if total else None


def evaluate(report, pilot):
    results = report['results']
    feedback = [(row, row['feedback']) for row in results if row.get('feedback')]
    conclusive = [(row, vote) for row, vote in feedback if row['verdict'] not in NONCONCLUSIVE]
    supported = [vote for row, vote in conclusive if row['verdict'] == 'sustentada']
    available = [row for row, vote in feedback if vote['source_present'] is True]
    predicted = [(row['confidence']['score'] / 100, vote['agree']) for row, vote in conclusive
                 if row['confidence']['score'] is not None]
    expected = report['scope'].get('estimate', {}).get('cost_usd')
    actual = report['usage']['cost_usd']
    scores = {
        'technical_rate': rate(report['technical_health']['affected_parts'], report['total']),
        'citation_accuracy': rate(pilot['citations_correct'], pilot['citations_present']) if pilot else None,
        'agreement': rate(sum(vote['agree'] for _, vote in conclusive), len(conclusive)),
        'false_support': rate(sum(not vote['agree'] for vote in supported), len(supported)),
        'coverage': rate(sum(row['verdict'] not in NONCONCLUSIVE for row in available), len(available)),
        'time_ratio': rate(pilot['tool_seconds'], pilot['manual_seconds']) if pilot else None,
        'ece': expected_error(predicted),
        'cost_error': abs(actual - expected) / expected if expected and not report['usage']['unconfirmed_calls'] else None,
        'budget_met': (actual <= pilot['budget_usd']) if pilot and not report['usage']['unconfirmed_calls'] else None,
        'reuse': pilot['reuse'] if pilot else None,
        'satisfaction': pilot['rating'] if pilot else None,
    }
    targets = {'technical_rate': ('max', .01), 'citation_accuracy': ('min', .97), 'agreement': ('min', .90),
               'false_support': ('max', .02), 'coverage': ('min', .75), 'time_ratio': ('max', .35), 'ece': ('max', .10),
               'cost_error': ('max', .20), 'budget_met': ('min', True), 'reuse': ('min', True), 'satisfaction': ('min', 9)}
    metrics = {name: {'value': scores[name], 'direction': direction, 'target': limit,
                      'passed': None if scores[name] is None else scores[name] <= limit if direction == 'max' else scores[name] >= limit}
               for name, (direction, limit) in targets.items()}
    return {'metrics': metrics, 'sample': len(feedback), 'conclusive_reviewed': len(conclusive), 'ece_sample': len(predicted),
            'record': pilot, 'completed': bool(pilot and feedback and all(item['passed'] is not None for item in metrics.values()))}
