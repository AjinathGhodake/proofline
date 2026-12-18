from proofline.recovery import consumers


def _t(tid, produces=(), consumes=(), dep_ids=()):
    return {'id': tid, 'status': 'pending', 'priority': 'must', 'produces': list(produces), 'consumes': list(consumes), 'dep_ids': list(dep_ids), 'recovery_used': [], 'max_steps': None, 'blocked_reason': None}


def test_consumers_share_produces():
    t1 = _t('T1', produces=['parser'])
    t2 = _t('T2', consumes=['parser'], dep_ids=['T1'])
    t3 = _t('T3', consumes=['store'], dep_ids=['T1'])
    t4 = {'id': 'T4', 'dep_ids': ['T1']}
    t5 = _t('T5', consumes=['parser'])
    tasks = [t1, t2, t3, t4, t5]
    assert [t['id'] for t in consumers(tasks, t1)] == ['T2']

    t6 = _t('T6', produces=['nothing'])
    t7 = _t('T7', consumes=['other'], dep_ids=['T6'])
    assert consumers([t6, t7], t6) == []
