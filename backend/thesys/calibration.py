"""Fit a monotone confidence mapping and measure ECE on a disjoint set."""
from collections import defaultdict


def expected_error(observations):
    bins = defaultdict(list)
    for probability, correct in observations:
        bins[min(9, int(probability * 10))].append((probability, correct))
    if not observations:
        return None
    return sum(abs(sum(value for value, _ in items) - sum(correct for _, correct in items))
               for items in bins.values()) / len(observations)


def lookup(mapping, score):
    return next((row['probability'] for row in mapping if score <= row['upper']), mapping[-1]['probability'])


def fit_calibration(observations):
    groups = sorted({row['group'] for row in observations})
    if len(observations) < 150 or len(groups) < 2:
        raise ValueError('A calibração exige pelo menos 150 veredictos avaliados e dois grupos independentes.')
    holdout = set(groups[::5])
    train = [row for row in observations if row['group'] not in holdout]
    valid = [row for row in observations if row['group'] in holdout]
    if len(train) < 75 or len(valid) < 30:
        raise ValueError('Separe grupos com pelo menos 75 casos de ajuste e 30 casos de validação.')
    by_score = defaultdict(list)
    for row in train:
        by_score[row['score']].append(row['correct'])
    blocks = []
    for score, gold in sorted(by_score.items()):
        blocks.append((score, sum(gold), len(gold)))
        while len(blocks) > 1 and blocks[-2][1] / blocks[-2][2] > blocks[-1][1] / blocks[-1][2]:
            right, left = blocks.pop(), blocks.pop()
            blocks.append((right[0], left[1] + right[1], left[2] + right[2]))
    mapping = [{'upper': score, 'probability': correct / total} for score, correct, total in blocks]
    return {'mapping': mapping, 'sample': len(observations), 'train': len(train), 'holdout': len(valid),
            'ece': expected_error([(lookup(mapping, row['score']), row['correct']) for row in valid])}
