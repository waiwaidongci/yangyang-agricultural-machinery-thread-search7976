"""Plan 5-gauge repair kits and read back go/no-go reports.

Every candidate gauge carries a go/no-go reading for each of the eight thread
forms. A kit certifies a form only when its five-bit reading word for that form
stays at Hamming distance three or more from every other form's word: then a
single reversed (copied backwards) reading still has a unique nearest form.
"""
from itertools import combinations
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import intake

FORM_COUNT = 8
GAUGE_COUNT = 12
KIT_CAPACITY = 5
MIN_DISTANCE = 3
FORM_IDS = tuple(f'f{index}' for index in range(FORM_COUNT))


def signature(value):
    if not isinstance(value, list) or len(value) != FORM_COUNT or any(type(bit) is not bool for bit in value):
        raise ValueError(f'readings must be a list of {FORM_COUNT} booleans, one per thread form f0..f7')
    return value


def kit_reading(value):
    if not isinstance(value, list) or len(value) != KIT_CAPACITY or any(type(bit) is not bool for bit in value):
        raise ValueError(f'reading must report one boolean for each of the {KIT_CAPACITY} gauges carried in the box')
    return value


def gauge_entry(entry):
    gauge = intake.identifier(entry.get('gauge'), 'gauge')
    return {'gauge': gauge, 'readings': signature(entry.get('readings'))}


def word(signatures, selected, form_index):
    word_value = 0
    for position, gauge_index in enumerate(selected):
        if signatures[gauge_index][form_index]:
            word_value |= 1 << position
    return word_value


def reading_to_word(reading):
    """Convert a per-gauge boolean list (gauge order first) into a word."""
    word_value = 0
    for position, bit in enumerate(reading):
        if bit:
            word_value |= 1 << position
    return word_value


def word_to_reading(word_value):
    return [bool((word_value >> position) & 1) for position in range(KIT_CAPACITY)]


def repairable_forms(signatures, selected):
    """Forms whose reading word is at least three bits from every other form."""
    words = [word(signatures, selected, form_index) for form_index in range(FORM_COUNT)]
    certified = set()
    for form_index, current in enumerate(words):
        if all(form_index == other or (current ^ words[other]).bit_count() >= MIN_DISTANCE
               for other in range(FORM_COUNT)):
            certified.add(form_index)
    return frozenset(certified), words


def evaluate_pools(gauge_ids, signatures):
    """Score every 5-of-N combination; selection is bounded (792 combinations)."""
    evaluated = []
    for selected in combinations(range(len(gauge_ids)), KIT_CAPACITY):
        certified, words = repairable_forms(signatures, selected)
        evaluated.append({'indices': selected, 'forms': certified, 'words': words})
    return evaluated


def pareto_front(evaluated):
    """Combinations whose certified form set no other combination strictly contains."""
    return [candidate for candidate in evaluated
            if not any(candidate['forms'] != other['forms'] and candidate['forms'] < other['forms']
                       for other in evaluated)]


def choose(front, target):
    """Guarantee the emergency form when possible, then maximise patrol coverage.

    Among combinations that certify the target, keep the widest certified sets;
    otherwise fall back to the widest sets overall so the patrol team does not
    lose coverage while the target is confirmed impossible.
    """
    candidates = [item for item in front if target in item['forms']]
    guaranteed = bool(candidates)
    candidates = candidates or front
    widest = max(len(item['forms']) for item in candidates)
    options = [item for item in candidates if len(item['forms']) == widest]
    options.sort(key=lambda item: item['indices'])
    return options[0], guaranteed


def setup(db):
    db.execute('''CREATE TABLE IF NOT EXISTS gauge_pool(
        pool_id TEXT PRIMARY KEY, form_ids TEXT NOT NULL, gauge_count INTEGER NOT NULL,
        digest TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) WITHOUT ROWID''')
    db.execute('''CREATE TABLE IF NOT EXISTS gauge_record(
        pool_id TEXT NOT NULL REFERENCES gauge_pool(pool_id), position INTEGER NOT NULL,
        gauge TEXT NOT NULL, readings TEXT NOT NULL, PRIMARY KEY(pool_id,position),
        UNIQUE(pool_id,gauge)
    ) WITHOUT ROWID''')
    db.execute('''CREATE TABLE IF NOT EXISTS repair_kit(
        box TEXT PRIMARY KEY, pool_id TEXT NOT NULL REFERENCES gauge_pool(pool_id),
        target TEXT, target_guaranteed INTEGER NOT NULL, gauges TEXT NOT NULL,
        form_words TEXT NOT NULL, repairable_forms TEXT NOT NULL, pareto_options INTEGER NOT NULL,
        plan_digest TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) WITHOUT ROWID''')
    db.execute('''CREATE TABLE IF NOT EXISTS kit_readback(
        box TEXT NOT NULL REFERENCES repair_kit(box), sequence INTEGER NOT NULL,
        reading TEXT NOT NULL, plausible_forms TEXT NOT NULL, identified TEXT,
        recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(box,sequence)
    ) WITHOUT ROWID''')


def require_pool(db, pool_id):
    pool = db.execute('SELECT * FROM gauge_pool WHERE pool_id=?', (pool_id,)).fetchone()
    if pool is None:
        raise ServiceError(404, 'gauge_pool_missing', 'Register the gauge pool before planning kits')
    return pool


def load_pool(db, pool_id):
    pool = require_pool(db, pool_id)
    rows = db.execute('SELECT gauge,readings FROM gauge_record WHERE pool_id=? ORDER BY position', (pool_id,)).fetchall()
    gauges = [row['gauge'] for row in rows]
    signatures = [json.loads(row['readings']) for row in rows]
    return pool, gauges, signatures


def register_pool(db, data):
    pool_id = intake.identifier(data.get('pool'), 'pool')
    gauges = data.get('gauges')
    if not isinstance(gauges, list) or len(gauges) != GAUGE_COUNT:
        raise ValueError(f'gauges must list exactly {GAUGE_COUNT} candidate gauges')
    cleaned = [gauge_entry(entry) for entry in gauges]
    gauge_ids = [entry['gauge'] for entry in cleaned]
    if len(set(gauge_ids)) != GAUGE_COUNT:
        raise ValueError('gauge identifiers must be unique within a pool')
    signatures = [entry['readings'] for entry in cleaned]
    digest = payload_hash({'gauges': cleaned})
    existing = db.execute('SELECT digest FROM gauge_pool WHERE pool_id=?', (pool_id,)).fetchone()
    if existing:
        if existing['digest'] != digest:
            raise ServiceError(409, 'gauge_pool_conflict', 'This pool identifier already records other gauges')
        return {'pool': pool_id, 'gauge_count': GAUGE_COUNT, 'form_count': FORM_COUNT, 'created': False}
    db.execute('INSERT INTO gauge_pool(pool_id,form_ids,gauge_count,digest) VALUES(?,?,?,?)',
               (pool_id, encode(list(FORM_IDS)), GAUGE_COUNT, digest))
    for position, entry in enumerate(cleaned):
        db.execute('INSERT INTO gauge_record(pool_id,position,gauge,readings) VALUES(?,?,?,?)',
                   (pool_id, position, entry['gauge'], encode(entry['readings'])))
    return {'pool': pool_id, 'gauge_count': GAUGE_COUNT, 'form_count': FORM_COUNT, 'created': True}


def plan_kit(db, data):
    pool_id = intake.identifier(data.get('pool'), 'pool')
    box = intake.identifier(data.get('box'), 'box')
    target_value = data.get('target')
    target = None
    if target_value is not None:
        intake.identifier(target_value, 'target')
        if target_value not in FORM_IDS:
            raise ValueError(f'target must be one of {", ".join(FORM_IDS)}')
        target = FORM_IDS.index(target_value)
    _, gauge_ids, signatures = load_pool(db, pool_id)
    evaluated = evaluate_pools(gauge_ids, signatures)
    front = pareto_front(evaluated)
    if target is not None:
        chosen, guaranteed = choose(front, target)
    else:
        chosen = sorted(front, key=lambda item: item['indices'])[0]
        guaranteed = False
    selected = chosen['indices']
    box_gauges = [gauge_ids[index] for index in selected]
    form_words = {FORM_IDS[index]: format(chosen['words'][index], f'0{KIT_CAPACITY}b') for index in range(FORM_COUNT)}
    certified = sorted(FORM_IDS[index] for index in chosen['forms'])
    plan = {'pool': pool_id, 'box': box, 'gauges': box_gauges, 'form_words': form_words,
            'repairable_forms': certified}
    plan_digest = payload_hash(plan)
    former = db.execute('SELECT plan_digest FROM repair_kit WHERE box=?', (box,)).fetchone()
    if former:
        if former['plan_digest'] != plan_digest:
            raise ServiceError(409, 'kit_box_conflict', 'This box number already carries a different kit')
        stored = db.execute('SELECT * FROM repair_kit WHERE box=?', (box,)).fetchone()
        return kit_payload(stored, created=False)
    db.execute('''INSERT INTO repair_kit(box,pool_id,target,target_guaranteed,gauges,form_words,
        repairable_forms,pareto_options,plan_digest) VALUES(?,?,?,?,?,?,?,?,?)''',
               (box, pool_id, target_value, int(guaranteed), encode(box_gauges), encode(form_words),
                encode(certified), len(front), plan_digest))
    stored = db.execute('SELECT * FROM repair_kit WHERE box=?', (box,)).fetchone()
    return kit_payload(stored, created=True)


def kit_payload(row, created):
    return {'box': row['box'], 'pool': row['pool_id'], 'target': row['target'],
            'target_guaranteed': bool(row['target_guaranteed']),
            'gauges': json.loads(row['gauges']), 'form_words': json.loads(row['form_words']),
            'repairable_forms': json.loads(row['repairable_forms']),
            'repairable_count': len(json.loads(row['repairable_forms'])),
            'pareto_options': row['pareto_options'], 'created': created}


def kit_report(db, data):
    box = intake.identifier(data.get('box'), 'box')
    row = db.execute('SELECT * FROM repair_kit WHERE box=?', (box,)).fetchone()
    if row is None:
        raise ServiceError(404, 'kit_missing', 'Repair kit box was not found')
    return kit_payload(row, created=False)


def require_kit(db, box):
    row = db.execute('SELECT * FROM repair_kit WHERE box=?', (box,)).fetchone()
    if row is None:
        raise ServiceError(404, 'kit_missing', 'Repair kit box was not found')
    return row


def read_back(db, data):
    box = intake.identifier(data.get('box'), 'box')
    planned = require_kit(db, box)
    reading = kit_reading(data.get('reading'))
    reported = reading_to_word(reading)
    form_words = json.loads(planned['form_words'])
    plausible = sorted(form_id for form_id in FORM_IDS
                       if (int(form_words[form_id], 2) ^ reported).bit_count() <= 1)
    identified = plausible[0] if len(plausible) == 1 else None
    sequence = db.execute('SELECT COALESCE(MAX(sequence),0)+1 FROM kit_readback WHERE box=?', (box,)).fetchone()[0]
    db.execute('INSERT INTO kit_readback(box,sequence,reading,plausible_forms,identified) VALUES(?,?,?,?,?)',
               (box, sequence, encode(reading), encode(plausible), identified))
    return {'box': box, 'sequence': sequence, 'reading': reading,
            'plausible_forms': plausible, 'identified': identified,
            'certified': json.loads(planned['repairable_forms'])}


def readback_history(db, data):
    box = intake.identifier(data.get('box'), 'box')
    require_kit(db, box)
    rows = db.execute('''SELECT sequence,reading,plausible_forms,identified,recorded_at
        FROM kit_readback WHERE box=? ORDER BY sequence''', (box,)).fetchall()
    return {'box': box, 'reports': [{'sequence': row['sequence'], 'reading': json.loads(row['reading']),
                                     'plausible_forms': json.loads(row['plausible_forms']),
                                     'identified': row['identified'], 'recorded_at': row['recorded_at']}
                                    for row in rows]}
