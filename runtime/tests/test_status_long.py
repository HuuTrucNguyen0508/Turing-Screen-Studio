import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from turzx_studio import nyx as nx
from turzx_studio.renderer import LayoutRenderer
from turzx_studio.dashboard_display import DashboardStats, dashboard_content, dashboard_rows
from turzx_studio.status_long import MAX_BYTES, StatusLongJobs, default_root, percent

NOW = 1_800_000_000.0
ROOT = Path(__file__).resolve().parents[2]
STEPS = [
    {'label': 'Plan', 'state': 'done'},
    {'label': 'Build', 'state': 'active', 'weight': 2, 'owner': 'Neon'},
    {'label': 'Ship', 'state': 'todo'},
]


class StatusLongJobsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.clock = NOW

    def write(self, name, steps=STEPS, updated=NOW - 60, probe=None, **state):
        directory = self.root / name
        directory.mkdir()
        body = {'report': {'goal': f'Goal {name}', 'steps': steps}, 'updatedAt': updated,
                'startedAt': updated, 'finishedAt': None, **state}
        (directory / 'report.json').write_text(json.dumps(body))
        if probe is not None:
            (directory / 'probe.json').write_text(json.dumps(probe))

    def jobs(self):
        return StatusLongJobs(self.root, clock=lambda: self.clock).snapshot()

    def test_percent_follows_weights_and_progress(self):
        self.assertAlmostEqual(percent(STEPS), 25.0)
        steps = [{'label': 'A', 'state': 'done', 'weight': 3}, {'label': 'B', 'state': 'active', 'progress': .5}]
        self.assertAlmostEqual(percent(steps), 87.5)
        self.assertEqual(percent([]), 0.0)

    def test_percent_uses_a_matching_watcher_count(self):
        self.assertAlmostEqual(percent(STEPS, {'step': 'Build', 'count': 50, 'total': 100}), 50.0)
        self.assertAlmostEqual(percent(STEPS, {'step': 'Other', 'count': 50, 'total': 100}), 25.0)
        self.assertAlmostEqual(percent(STEPS, {'step': 'Build', 'count': 500, 'total': 100}), 75.0)
        self.assertAlmostEqual(percent(STEPS, {'step': 'Build', 'count': 5, 'total': 0}), 25.0)

    def test_shows_running_jobs_newest_first_and_at_most_two(self):
        self.write('old', updated=NOW - 300)
        self.write('new', updated=NOW - 10, probe={'step': 'Build', 'count': 1, 'total': 2, 'at': NOW - 5})
        self.write('mid', updated=NOW - 100)
        jobs = self.jobs()
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0], {'label': 'Build', 'owner': 'Neon', 'blocked': False, 'percent': 50})
        self.assertEqual(jobs[1]['percent'], 25)

    def test_skips_finished_stopped_stale_and_broken_jobs(self):
        self.write('finished', finishedAt=NOW - 5)
        self.write('closed', closed=True)
        self.write('stale', updated=NOW - 3 * 3600)
        self.write('nosteps', steps=[])
        self.write('badsteps', steps=['x'])
        (self.root / 'garbage').mkdir()
        (self.root / 'garbage' / 'report.json').write_text('{not json')
        (self.root / 'huge').mkdir()
        (self.root / 'huge' / 'report.json').write_text(' ' * (MAX_BYTES + 1))
        (self.root / 'file.txt').write_text('not a job')
        self.assertEqual(self.jobs(), [])

    def test_a_recent_watcher_keeps_an_old_report_alive(self):
        self.write('watched', updated=NOW - 3 * 3600, probe={'step': 'Build', 'count': 1, 'total': 4, 'at': NOW - 1})
        self.assertEqual(len(self.jobs()), 1)

    def test_blocked_step_wins_and_goal_stands_in_without_one(self):
        self.write('blocked', steps=[{'label': 'Wait for approval', 'state': 'blocked'}, {'label': 'B', 'state': 'active'}])
        self.write('todo', steps=[{'label': 'B', 'state': 'todo'}], updated=NOW - 120)
        jobs = self.jobs()
        self.assertEqual((jobs[0]['label'], jobs[0]['blocked']), ('Wait for approval', True))
        self.assertEqual((jobs[1]['label'], jobs[1]['owner']), ('Goal todo', ''))

    def test_a_later_blocked_step_outranks_an_earlier_active_one(self):
        self.write('both', steps=[{'label': 'Build', 'state': 'active'}, {'label': 'Approve deploy', 'state': 'blocked'}])
        self.assertEqual((self.jobs()[0]['label'], self.jobs()[0]['blocked']), ('Approve deploy', True))

    def test_percent_rounds_like_the_chat_card(self):
        self.write('point57', steps=[{'label': 'A', 'state': 'active', 'progress': .57}])
        self.write('twothirds', steps=[{'label': 'A', 'state': 'done'}, {'label': 'B', 'state': 'done'},
                                       {'label': 'C', 'state': 'todo'}], updated=NOW - 120)
        self.assertEqual([job['percent'] for job in self.jobs()], [57, 67])

    def test_many_old_folders_never_hide_a_new_job(self):
        for index in range(70):
            self.write(f'a-old-{index:02d}', finishedAt=NOW - 600)
            os.utime(self.root / f'a-old-{index:02d}', (1_000_000_000, 1_000_000_000))
        self.write('z-running')
        self.assertEqual([job['label'] for job in self.jobs()], ['Build'])

    def test_missing_root_and_cache(self):
        self.assertEqual(StatusLongJobs(self.root / 'absent').snapshot(), [])
        collector = StatusLongJobs(self.root, clock=lambda: self.clock)
        self.assertEqual(collector.snapshot(), [])
        self.write('late')
        self.assertEqual(collector.snapshot(), [])
        self.clock += 6
        self.assertEqual(len(collector.snapshot()), 1)

    def test_default_root_follows_xdg_cache_home(self):
        with mock.patch.dict(os.environ, {'XDG_CACHE_HOME': '/x/cache'}):
            self.assertEqual(default_root(), Path('/x/cache/status-long'))


class ThreadsPayloadTest(unittest.TestCase):
    widget = {'settings': {'source': 't3-threads', 'label': 'Threads', 'style': 'rows'}}

    def content(self, jobs, activity=None):
        return dashboard_content(self.widget, DashboardStats(None, activity, jobs=jobs), now=NOW)

    def test_jobs_reach_the_rows_even_without_t3_activity(self):
        jobs = [{'label': 'Build\nnow', 'owner': 'Neon', 'blocked': False, 'percent': 57}]
        rows = dashboard_rows(self.content(jobs)['detail'])
        self.assertEqual(rows['jobs'], [{'label': 'Build now', 'owner': 'Neon', 'blocked': False, 'percent': 57}])
        self.assertIsNone(rows['working'])

    def test_rows_are_bounded_and_cleaned(self):
        jobs = [{'label': f'Job {i}', 'percent': 400} for i in range(5)] + [{'label': ''}, 'x']
        rows = dashboard_rows(self.content(jobs)['detail'])['jobs']
        self.assertEqual([row['label'] for row in rows], ['Job 0', 'Job 1'])
        self.assertEqual(rows[0]['percent'], 0)

    def test_only_the_rows_style_carries_jobs(self):
        card = {'settings': {'source': 't3-threads', 'label': 'Threads'}}
        jobs = [{'label': 'Build', 'percent': 5}]
        self.assertEqual(dashboard_content(card, DashboardStats(None, jobs=jobs), now=NOW),
                         dashboard_content(card, DashboardStats(None, jobs=[]), now=NOW))

    def test_no_jobs_leaves_the_payload_unchanged(self):
        self.assertEqual(self.content(None), self.content([]))
        self.assertNotIn('jobs', json.loads(self.content([])['detail']))

    def test_payload_changes_only_with_what_is_shown(self):
        job = {'label': 'Build', 'owner': 'Neon', 'blocked': False, 'percent': 57}
        self.assertEqual(self.content([job]), self.content([dict(job)]))
        self.assertNotEqual(self.content([job]), self.content([{**job, 'percent': 58}]))


class SheetRowsTest(unittest.TestCase):
    def drawn(self, jobs, palette=None):
        doc = json.loads((ROOT / 'layouts/frost-sheet.json').read_text())
        renderer = LayoutRenderer()
        activity = {'status': 'live', 'working': 1, 'threads': [{'title': 'A thread', 'provider': 'codex', 'status': 'running'}]}
        with mock.patch.object(renderer, '_draw_text', wraps=renderer._draw_text) as text:
            renderer.render(doc, stats=DashboardStats(None, activity, jobs=jobs), palette=palette).close()
        return [call.args[2] for call in text.call_args_list]

    def test_jobs_come_before_threads_in_frost_and_nyx(self):
        jobs = [{'label': 'Build it', 'owner': 'Neon', 'blocked': False, 'percent': 57},
                {'label': 'Wait', 'owner': '', 'blocked': True, 'percent': 10}]
        for palette in (None, nx.PALETTE):
            labels = self.drawn(jobs, palette)
            for expected in ('Build it', '57%', 'Neon', 'Wait', 'Blocked', 'A thread'):
                self.assertIn(expected, labels)
            self.assertLess(labels.index('Build it'), labels.index('A thread'))

    def test_nyx_job_meter_never_turns_rose(self):
        from PIL import Image
        images = []
        for warn in (True, False):
            card = Image.new('RGB', (200, 40))
            nx.paint_meter(card, (0, 0), 0, 160, 8, .95, warn)
            images.append(card.tobytes())
        self.assertNotEqual(*images)
        jobs = [{'label': 'Nearly', 'owner': '', 'blocked': False, 'percent': 95}]
        with mock.patch.object(nx, 'paint_meter', wraps=nx.paint_meter) as meter:
            self.drawn(jobs, nx.PALETTE)
        self.assertIn(False, [call.args[6] if len(call.args) > 6 else call.kwargs.get('warn', True) for call in meter.call_args_list])

    def test_without_jobs_the_slot_is_unchanged(self):
        self.assertEqual(self.drawn(None), self.drawn([]))
        self.assertFalse([label for label in self.drawn([]) if label.endswith('%') and label[:-1].isdigit()])

    def test_jobs_never_push_past_the_slot(self):
        jobs = [{'label': f'Job {i}', 'owner': '', 'blocked': False, 'percent': i} for i in range(3)]
        labels = self.drawn(jobs)
        self.assertIn('Job 1', labels)
        self.assertNotIn('Job 2', labels)


if __name__ == '__main__':
    unittest.main()
