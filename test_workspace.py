"""Offline regression tests. No real account, desktop actions or project files."""
from datetime import datetime, timezone
from decimal import Decimal
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import api_usage
from codex_bridge import Codex
import inventory
import workspace as w
from routing import choose, ordered


class QueueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = temp.name
        for option in [patch.object(w, 'FILE', Path(temp.name) / 'state.json'),
                       patch.dict(w.PROFILES, {'ChatGPT': Path(temp.name)}, clear=True),
                       patch.object(w, 'daemon'), patch.object(w, 'ApiUsage')]:
            option.start()
            self.addCleanup(option.stop)
        self.ws = w.Workspace()
        self.ws.settings['notify'] = False
        self.add()

    def add(self, **changes):
        data = dict(op='add', folder=self.folder, title='sample', prompt='Write sample',
                    auto=True, pc=False)
        self.ws.change({**data, **changes})
        return self.ws.jobs[-1]

    def schedule(self, allowed):
        self.ws.limits = {'allowed': allowed, 'exhausted': not allowed,
                          'windows': [{'left': 60 if allowed else 0}]}
        self.ws.checked = time.time()
        self.ws.schedule('ChatGPT')

    def checklist_job(self, payment='project'):
        self.ws.jobs.clear()
        self.rules('empty')
        self.key = 'ChatGPT/folder/' + self.folder
        steps = [dict(step='Skip this', status='completed'),
                 dict(step='First change', status='pending'), dict(step='Final test', status='pending')]
        self.ws.change(dict(op='checklist', key=self.key, profile='ChatGPT', items=steps))
        return self.add(continuous=self.key, approved=steps, payment=payment)

    def finish_item(self, result='ok'):
        run = self.ws.active
        with patch.object(w, 'Codex') as client:
            c = client.return_value
            c.run_model = 'fixture'
            c.account_type.return_value = 'chatgpt'
            c.start.return_value = 'saved'
            c.call.return_value = {'turn': {'id': 'turn'}}
            def events():
                text = 'Verified.' if result == 'ok' else 'Needs permission.'
                if result == 'ok' and run.job.get('continuous'):
                    text += '\n' + run.marker
                yield dict(method='item/completed', params=dict(threadId='saved', turnId='turn',
                            item=dict(type='agentMessage', text=text, phase='final_answer')))
                yield dict(method='turn/completed', params=dict(threadId='saved',
                            turn=dict(id='turn', status='completed')))
            c.events.get.side_effect = events()
            run.execute()
            return c.call.call_args.args[1]['input'][0]['text']

    def test_older_continuous_approval_remains_included_only(self):
        self.checklist_job().pop('payment')
        self.ws._project_key = 'test'
        self.schedule(False)
        self.assertIsNone(self.ws.active)
        self.schedule(True)
        self.assertIn('First change', self.finish_item())
        self.assertEqual(self.ws.jobs[0]['state'], 'Queued')
        self.ws = w.Workspace()
        self.schedule(False)
        self.assertIsNone(self.ws.active)
        self.schedule(True)
        self.assertIn('Final test', self.finish_item())
        self.schedule(True)
        self.assertIsNone(self.ws.active)
        self.assertEqual(self.ws.jobs[0]['state'], 'Done')
        self.assertTrue(all(i['status']=='completed' for i in self.ws.settings['checklists'][self.key]))

    def test_continuous_zero_rule_waits_for_exhaustion_then_back_to_codex(self):
        job = self.checklist_job()
        ws = self.ws
        ws._project_key = 'test'
        ws.settings['reserve'] = 20
        self.rules('empty')
        for limits in (None, dict(allowed=False,windows=[dict(left=0)]),
                       dict(allowed=True,exhausted=True,windows=[dict(left=0)]),
                       dict(allowed=False,exhausted=True,windows=[dict(left=5)]),
                       dict(allowed=True,windows=[dict(left=15)])):
            ws.limits = limits
            ws.schedule('ChatGPT')
            self.assertIsNone(ws.active)
        self.rules('never')
        self.schedule(False)
        self.assertIsNone(ws.active)
        self.rules('empty')
        self.schedule(False)
        self.assertEqual(ws.active.source,'api')
        self.assertIn('First change',self.finish_item())
        self.assertEqual(job['state'],'Queued')
        self.assertEqual(job['approved'][1]['status'],'completed')
        ws.api.refresh.assert_called()
        self.ws = w.Workspace()
        self.schedule(True)
        self.assertEqual(self.ws.active.source,'codex')
        self.assertIn('Final test',self.finish_item())
        self.schedule(False)
        self.assertEqual(self.ws.jobs[0]['state'],'Done')
        self.assertIsNone(self.ws.active)

    def test_continuous_reserve_boundary_and_return_after_restart(self):
        job = self.checklist_job()
        ws = self.ws
        ws.change(dict(op='reserve', reserve=20))
        self.rules('reserve')
        ws.limits = dict(allowed=True, exhausted=False, windows=[dict(left=75), dict(left=20)])
        ws.checked = time.time()
        ws.schedule('ChatGPT')
        self.assertIsNone(ws.active)
        self.assertEqual(ws.route(job).reason, 'Needs API project key')
        ws._project_key = 'test'
        ws.schedule('ChatGPT')
        self.assertEqual(ws.active.source, 'api')
        self.rules('reserve', 'High')
        self.assertFalse(ws.active.cancelled)
        self.assertIn('First change', self.finish_item())
        self.ws = w.Workspace()
        self.ws._project_key = 'test'
        self.ws.limits = dict(allowed=True, windows=[dict(left=21), dict(left=95)])
        self.ws.checked = time.time()
        self.ws.schedule('ChatGPT')
        self.assertEqual(self.ws.active.source, 'codex')
        self.assertEqual(self.ws.active.job['thread'], 'saved')
        self.assertIn('Final test', self.finish_item())
        self.assertEqual(self.ws.jobs[0]['state'], 'Done')

    def test_continuous_reserve_permission_and_usage_guards(self):
        job = self.checklist_job()
        ws = self.ws
        ws.change(dict(op='reserve', reserve=20))
        ws._project_key = 'test'
        self.rules('reserve')
        for limits in (None, dict(allowed=True, windows=[dict(left=0)]),
                       dict(allowed=False, windows=[dict(left=15)]),
                       dict(allowed=True, windows=[dict(left=10), dict(left=None)])):
            ws.limits = limits
            ws.schedule('ChatGPT')
            self.assertIsNone(ws.active)
        ws.limits = dict(allowed=True, windows=[dict(left=15)])
        ws.checked = time.time()
        ws.settings['budget'] = 10
        ws.api.snapshot.return_value = dict(connected=True, spent=10, checked=ws.checked)
        ws.schedule('ChatGPT')
        self.assertIsNone(ws.active)
        ws.api.snapshot.return_value['spent'] = 1
        ws.schedule('ChatGPT')
        self.assertEqual(ws.active.source, 'api')
        self.rules('empty')
        self.assertTrue(ws.active.cancelled)
        self.assertFalse(ws.route(job).source)
        self.rules('reserve')
        ws.limits = dict(allowed=False, exhausted=True, windows=[dict(left=0)])
        self.assertEqual(ws.route(job).source, 'api')
        job.pop('payment')
        self.assertFalse(ws.route(job).source)

    def test_continuous_fallback_held_on_budget_stale_data_or_revoke(self):
        job = self.checklist_job()
        ws = self.ws
        ws._project_key = 'test'
        ws.settings['budget'] = 10
        good = dict(connected=True,spent=4,checked=time.time())
        for extra in [dict(connected=False),dict(busy=True),dict(spent=10),dict(orgLimit=4),
                      dict(error='Unavailable'),dict(checked=time.time()-901)]:
            ws.api.snapshot.return_value = {**good,**extra}
            self.schedule(False)
            self.assertIsNone(ws.active)
        ws.api.snapshot.return_value = good
        self.schedule(False)
        self.assertEqual(ws.active.source,'api')
        self.rules('never')
        self.assertTrue(ws.active.cancelled)
        with patch.object(w,'Codex') as client:
            ws.active.execute()
            client.return_value.call.assert_not_called()
        self.assertEqual(job['state'],'Paused')
        self.assertEqual(job['approved'][1]['status'],'pending')

    def test_paid_only_project_and_pinned_task_never_consume_codex(self):
        ws = self.ws
        job = ws.jobs[0]
        with self.assertRaisesRegex(ValueError,'Allow paid'):
            self.add(payment='api_only')
        with self.assertRaisesRegex(ValueError,'Allow paid'):
            ws.change(dict(op='task_model',id=job['id'],payment='api_only',model='',effort=''))
        self.assertEqual(len(ws.jobs),1)
        self.rules('api_only')
        self.schedule(True)
        self.assertIsNone(ws.active)
        self.assertIn('project key',ws.route(job).reason)
        ws._project_key = 'test'
        ws.limits = None
        self.assertEqual(ws.route(job).source,'api')
        ws.change(dict(op='task_model',id=job['id'],payment='api_only',model='',effort=''))
        self.rules('never')
        self.schedule(True)
        self.assertIsNone(ws.active)
        self.assertIn('permission',ws.route(job).reason)
        self.rules('empty')
        self.ws = w.Workspace()
        self.ws._project_key = 'test'
        self.schedule(True)
        self.assertEqual(self.ws.active.source,'api')
        self.assertEqual(self.ws.jobs[0]['payment'],'api_only')
        self.rules('never')
        self.assertTrue(self.ws.active.cancelled)

    def test_paid_only_checklist_runs_each_item_on_api(self):
        job = self.checklist_job('api_only')
        ws = self.ws
        ws._project_key = 'test'
        for item in ('First change','Final test'):
            ws.limits = None
            ws.checked = 0
            ws.schedule('ChatGPT')
            self.assertEqual(ws.active.source,'api')
            self.assertIn(item,self.finish_item())
        self.assertEqual(job['state'],'Done')
        self.schedule(True)
        self.assertIsNone(ws.active)

    def test_included_allowance_outage_only_dispatches_explicit_api_only_after_identity_check(self):
        ws = self.ws
        self.rules('reserve')
        ordinary = ws.jobs[0]
        paid = self.add(payment='api_only')
        ws.owner = Mock()
        ws._project_key = 'test'
        schedule = ws.schedule
        def one_cycle(profile):
            schedule(profile)
            ws.closing = True
        with patch.object(w,'Codex') as client, patch.object(w,'matches',return_value=True) as matches, \
             patch.object(ws,'schedule',side_effect=one_cycle):
            client.return_value.limits.side_effect = RuntimeError('No usage data')
            ws.monitor()
            matches.assert_called_once()
        self.assertIs(ws.active.job,paid)
        self.assertEqual(ws.active.source,'api')
        self.assertEqual(ordinary['state'],'Waiting')
        self.assertIsNone(ws.limits)
        self.assertIn('No usage data',ws.error)

    def test_fallback_rechecks_exhaustion_before_each_checklist_turn(self):
        job = self.checklist_job()
        ws = self.ws
        ws._project_key = 'test'
        self.schedule(False)
        self.assertEqual(ws.active.source,'api')
        def recovered(*args):
            ws.limits = dict(allowed=True,windows=[dict(left=85)])
            return 'saved'
        with patch.object(w,'Codex') as client:
            client.return_value.start.side_effect = recovered
            ws.active.execute()
            client.return_value.call.assert_not_called()
        self.assertEqual(job['state'],'Waiting')
        self.assertFalse(job['sent'])
        self.assertEqual(job['approved'][1]['status'],'pending')
        self.schedule(True)
        self.assertEqual(ws.active.source,'codex')

    def test_legacy_checklist_needs_review_for_paid_only_folder(self):
        job = self.checklist_job()
        job.pop('payment')
        self.ws._project_key = 'test'
        self.rules('api_only')
        self.schedule(True)
        self.assertIsNone(self.ws.active)
        self.assertIn('Review',self.ws.route(job).reason)
        self.ws.change(dict(op='task_model',id=job['id'],payment='project',model='',effort=''))
        self.schedule(True)
        self.assertEqual(self.ws.active.source,'api')

    def test_continuous_no_unconfirmed_or_changed_work(self):
        job = self.checklist_job()
        with self.assertRaises(ValueError):
            self.add(continuous=self.key, approved=job['approved'])
        self.schedule(True)
        self.finish_item('blocked')
        self.schedule(True)
        self.assertIsNone(self.ws.active)
        self.assertEqual(job['state'], 'Review')
        self.assertEqual(job['approved'][1]['status'], 'pending')
        self.ws.change(dict(op='run', id=job['id']))
        self.ws.settings['checklists'][self.key][1]['step'] = 'Changed'
        self.schedule(True)
        self.assertIsNone(self.ws.active)
        self.assertEqual(job['state'], 'Review')

    def test_limit_dispatch_once_and_recover(self):
        self.schedule(False)
        self.assertEqual(self.ws.jobs[0]['state'], 'Waiting')
        self.ws = w.Workspace()
        self.schedule(True)
        self.schedule(True)
        job = self.ws.jobs[0]
        self.assertEqual((job['runs'], job['state']), (1, 'Running'))
        self.ws = w.Workspace()
        self.schedule(True)
        self.assertEqual(self.ws.jobs[0]['state'], 'Review')
        self.assertIsNone(self.ws.active)

    def test_thread_project_override_persists_in_catalog_and_index(self):
        thread = dict(title='Saved chat', id='thread', active=False, updated=time.time(), cwd=self.folder,
                      turn='interrupted', archived=False, profile='ChatGPT', reply='Last reply', project='a')
        self.ws.settings['profile'] = 'ChatGPT'
        self.ws.catalog['ChatGPT'] = dict(projects=[dict(id='a', name='My work', roots=[dict(path=self.folder)]),
                                                   dict(id='b', name='Empty', roots=[])],
                                          threads=[thread.copy()], warning='', loading=False)
        self.ws.threads = [thread.copy()]
        self.ws.change(dict(op='thread_project', profile='ChatGPT', thread='thread', project='b'))
        self.assertEqual(self.ws.settings['threadProjects']['ChatGPT']['thread'], 'b')
        self.assertEqual(self.ws.catalog['ChatGPT']['threads'][0]['project'], 'b')
        self.assertEqual(self.ws.threads[0]['project'], 'b')
        row = next(r for r in inventory.indexed_rows('ChatGPT', self.ws.catalog['ChatGPT'], self.ws.settings,
                                                     self.ws.jobs) if r.get('projectId') == 'b')
        self.assertEqual(row['name'], 'Empty')
        self.assertEqual(row['threads'][0]['project'], 'b')
        fresh = w.Workspace()
        catalog = dict(self.ws.catalog['ChatGPT'], threads=[thread.copy()])
        fresh.catalog['ChatGPT'] = fresh._apply_thread_projects('ChatGPT', catalog)
        fresh.threads = catalog['threads']
        self.assertEqual(fresh.threads[0]['project'], 'b')
        fresh.change(dict(op='thread_project', profile='ChatGPT', thread='thread', project=''))
        again = w.Workspace()
        catalog = dict(catalog, threads=[thread.copy()])
        again._apply_thread_projects('ChatGPT', catalog)
        self.assertEqual(catalog['threads'][0]['project'], '')
        rows = list(inventory.indexed_rows('ChatGPT',catalog,again.settings,again.jobs))
        self.assertTrue(all(not row['threads'] for row in rows if row['kind'] == 'project'))
        self.assertEqual(next(r for r in rows if r['kind'] == 'folder')['threads'][0]['id'], 'thread')
        for change in (dict(thread='gone', project='b'), dict(thread='thread', project='gone'),
                       dict(thread='thread', profile='different', project='b')):
            with self.assertRaises(ValueError):
                fresh.change(dict(op='thread_project', **change))
        self.assertEqual(fresh.settings['threadProjects'], {'ChatGPT': {'thread': ''}})

    def test_pause_order_and_stop(self):
        second = self.add(title='second')
        self.ws.change({'op':'up','id':second['id']})
        self.schedule(True)
        self.assertIs(self.ws.active.job, second)
        self.ws.change({'op':'stop'})
        self.assertTrue(self.ws.active.cancelled)
        self.assertFalse(self.ws.settings['enabled'])
        self.ws = w.Workspace()
        self.schedule(True)
        self.assertIsNone(self.ws.active)

    def test_pc_restart_and_manual_dispatch(self):
        self.ws.jobs[0]['auto'] = False
        pc = self.add(pc=True)
        self.ws.access['input'] = True
        self.ws = w.Workspace()
        self.schedule(True)
        self.assertFalse(any(self.ws.access.values()))
        self.assertIsNone(self.ws.active)
        self.ws.change({'op':'run','id':self.ws.jobs[0]['id']})
        self.schedule(True)
        self.assertNotEqual(self.ws.active.job['id'],pc['id'])

    def test_action_denials(self):
        self.ws.jobs[0]['pc'] = True
        self.ws.settings['apps'] = ['sample']
        self.ws.access['input'] = True
        self.schedule(True)
        run = self.ws.active
        run.approve = Mock(return_value=False)
        with patch.object(w, 'helper') as helper:
            for action,args in [('inspect_app',{'app':'other'}),('inspect_app',{'app':'sample'}),
                                ('click',{'app':'sample','control':'unknown'}),('screenshot',{})]:
                with self.assertRaises(ValueError):
                    run.desktop_action(action,args)
            helper.assert_not_called()
            self.assertEqual(run.approve.call_count, 1)

    def test_elicitation_scope(self):
        job = self.ws.jobs[0]
        job.update(pc=True,thread='abc')
        run = w.Run(self.ws, job)
        run.client = Mock()
        for server,thread,expected in [('custom_pc','abc','accept'),('other','abc','decline'),
                                       ('custom_pc','other','decline')]:
            run.request({'method':'mcpServer/elicitation/request','id':1,
                         'params':{'serverName':server,'threadId':thread,
                          '_meta':{'codex_approval_kind':'mcp_tool_call','tool_name':'inspect_app'}}})
            self.assertEqual(run.client.send.call_args.args[0]['result']['action'], expected)

    def test_changed_thread_holds_for_review(self):
        client = Codex.__new__(Codex)
        client.call = Mock(side_effect=[{'thread':{'status':{'type':'idle'}}},
                                        {'data':[{'id':'new','status':'completed'}]}])
        with self.assertRaisesRegex(RuntimeError, 'different turn'):
            client.start(dict(thread='abc',folder=self.folder,lastTurn='old'),False)
        self.assertEqual(client.call.call_count, 2)

    def test_all_windows_must_allow_dispatch(self):
        client = Codex.__new__(Codex)
        client.call = Mock(return_value={'rateLimits':{'primary':{'usedPercent':55},
                                                  'secondary':{'usedPercent':100}}})
        self.assertFalse(client.limits()['allowed'])
        client.call.return_value = {'rateLimits':{}}
        with self.assertRaises(RuntimeError):
            client.limits()

    def rules(self, fallback, priority='Normal', folder=None):
        self.ws.change(dict(op='project', folder=folder or self.folder, fallback=fallback, priority=priority))

    def test_priority_and_folder_policy_survive_restart(self):
        urgent = Path(self.folder, 'important')
        urgent.mkdir()
        first, second = self.ws.jobs[0], self.add(title='urgent',folder=str(urgent))
        third = self.add(title='urgent second',folder=str(urgent))
        self.rules('empty','High',str(urgent))
        self.rules('never','Low')
        self.ws.change(dict(op='up',id=third['id']))
        self.ws = w.Workspace()
        jobs = ordered(self.ws.jobs,self.ws.settings)
        self.assertEqual([j['id'] for j in jobs],[third['id'],second['id'],first['id']])
        self.schedule(True)
        self.assertEqual(self.ws.active.job['title'],'urgent second')
        self.assertEqual(self.ws.active.source,'codex')

    def test_missing_key_skips_high_priority_and_uses_next_eligible(self):
        path = Path(self.folder,'other')
        path.mkdir()
        self.rules('never','High')
        other = self.add(title='other',folder=str(path))
        self.rules('empty','Low',str(path))
        self.schedule(False)
        self.assertIsNone(self.ws.active)
        self.ws.configure_api('gpt-5.4-mini',0,project_key='sk-project-dummy')
        self.schedule(False)
        self.assertIs(self.ws.active.job,other)
        self.assertEqual(self.ws.active.source,'api')
        self.assertEqual(self.ws.jobs[0]['state'],'Waiting')

    def test_reserve_uses_lowest_window_and_gates_manual_runs(self):
        self.ws.change(dict(op='reserve',reserve=25))
        self.ws.change(dict(op='run',id=self.ws.jobs[0]['id']))
        self.ws.limits = {'allowed':True,'windows':[{'left':75},{'left':25}]}
        self.ws.schedule('ChatGPT')
        self.assertIsNone(self.ws.active)
        self.assertTrue(self.ws.jobs[0]['once'])
        self.ws.limits['windows'][1]['left'] = 26
        self.ws.schedule('ChatGPT')
        self.assertEqual(self.ws.active.source,'codex')
        self.ws.limits['windows'][1]['left'] = 24
        self.ws.schedule('ChatGPT')
        self.assertIn('reserve',self.ws.active.hold)

    def test_paid_routing_requires_explicit_trigger(self):
        self.ws.configure_api('gpt-5.4-mini',0,project_key='sk-dummy')
        self.ws.change(dict(op='reserve',reserve=25))
        job = self.ws.jobs[0]
        self.ws.limits = {'allowed':True,'windows':[{'left':20}]}
        self.rules('empty')
        self.assertFalse(self.ws.route(job).source)
        self.rules('reserve')
        self.assertEqual(self.ws.route(job).source,'api')
        self.ws.limits['windows'][0]['left'] = 80
        self.assertEqual(self.ws.route(job).source,'codex')
        self.ws.limits = {'allowed':False,'exhausted':True,'windows':[{'left':0}]}
        self.rules('never')
        self.assertFalse(self.ws.route(job).source)
        self.rules('empty')
        self.assertEqual(self.ws.route(job).source,'api')
        self.ws.change(dict(op='stop'))
        self.assertFalse(self.ws.route(job).source)
        self.assertNotIn('sk-dummy',w.FILE.read_text())

    def test_no_charges_on_unknown_usage_or_account_restriction(self):
        self.ws.configure_api('gpt-5.4-mini',0,project_key='sk-dummy')
        self.rules('reserve')
        job = self.ws.jobs[0]
        self.assertFalse(self.ws.route(job).source)
        client = Codex.__new__(Codex)
        limit = {'primary':{'usedPercent':100}}
        for allowed,extra in [(None,{}),(True,{}),(False,{'spendControlReached':True}),
                              (False,{'rateLimitReachedType':'workspace_member_usage_limit_reached'})]:
            client.call = Mock(return_value={'ordinaryUsageAllowed':allowed,'rateLimits':{**limit,**extra}})
            self.ws.limits = client.limits()
            self.assertFalse(self.ws.route(job).source)
        client.call = Mock(return_value={'ordinaryUsageAllowed':False,'rateLimits':limit})
        self.ws.limits = client.limits()
        self.assertEqual(self.ws.route(job).source,'api')

    def test_budget_guard_needs_current_report(self):
        self.ws.configure_api('gpt-5.4-mini',10,project_key='sk-dummy')
        self.rules('empty')
        now = datetime(2026,12,30,tzinfo=timezone.utc).timestamp()
        job = self.ws.jobs[0]
        empty = {'allowed':False,'exhausted':True,'windows':[{'left':0}]}
        report = {'connected':True,'spent':5,'checked':now-1}
        for extra in [{'connected':False},{'spent':10},{'spent':12},{'error':'Unavailable'},
                      {'checked':now-901},{'spent':float('nan')}]:
            self.assertFalse(choose(job,self.ws.settings,empty,True,{**report,**extra},False,now).source)
        self.assertEqual(choose(job,self.ws.settings,empty,True,report,False,now).source,'api')

    def test_api_error_does_not_retry_or_reveal_credentials(self):
        key = 'sk-fake-project-token'
        self.rules('empty')
        self.ws.configure_api('gpt-5.4-mini',0,project_key=key)
        with patch.object(w,'Codex') as client:
            client.return_value.authenticate_paid.side_effect = RuntimeError('failed ' + key)
            self.schedule(False)
            self.ws.active.execute()
            client.return_value.call.assert_not_called()
        self.assertEqual(self.ws.jobs[0]['state'],'Review')
        self.assertNotIn(key,w.FILE.read_text())
        self.schedule(False)
        self.assertIsNone(self.ws.active)

    def test_rejected_session_key_holds_only_paid_runs(self):
        self.rules('empty')
        self.ws.configure_api('example', 0, project_key='sk-fixture')
        with patch.object(w, 'inspect_model', return_value='rejected'), \
             patch.object(w, 'daemon', side_effect=lambda fn: fn()):
            self.ws.test_project_key('example', None, lambda result: self.assertEqual(result, 'rejected'))
        self.schedule(False)
        self.assertIsNone(self.ws.active)
        self.assertIn('key rejected', self.ws.route(self.ws.jobs[0]).reason)
        self.schedule(True)
        self.assertEqual(self.ws.active.source, 'codex')

    def test_api_permission_revoked_stops_paid_turn(self):
        self.rules('empty')
        self.ws.configure_api('gpt-5.4-mini',0,project_key='sk-fake')
        self.schedule(False)
        self.rules('never')
        self.assertTrue(self.ws.active.cancelled)

    def test_reserve_retries_only_the_turn_start_race(self):
        client = Codex.__new__(Codex)
        client.send = Mock()
        client.incoming = Mock()
        client.incoming.get.side_effect = [
            {'id':'reserve-0','error':{'message':'no active turn to interrupt'}},
            {'id':'reserve-1','result':{}}
        ]
        finished = Mock()
        finished.is_set.return_value = False
        finished.wait.side_effect = [False, True]
        client.pause_at_reserve('thread','specific-turn',finished)
        self.assertEqual(client.send.call_count,2)
        for sent in client.send.call_args_list:
            self.assertEqual(sent.args[0]['params'],{'threadId':'thread','turnId':'specific-turn'})

    def test_completed_turn_wins_interruption_race(self):
        self.schedule(True)
        active = self.ws.active
        active.job['thread'] = 'sample'
        active.turn = 'finished-turn'
        active.hold = 'Reserve reached'
        active.client = Mock()
        active.client.events.get.return_value = {'method':'turn/completed',
            'params':{'threadId':'sample','turn':{'id':'finished-turn','status':'completed'}}}
        self.assertEqual(active.watch()[0],'Done')

    def test_api_uses_saved_thread_and_reverts_when_codex_returns(self):
        self.rules('empty')
        self.ws.configure_api('gpt-5.4-mini',0,project_key='sk-fake')
        job = self.ws.jobs[0]
        job.update(thread='saved',sent=True,lastTurn='previous')
        self.ws.checked = time.time()
        with patch.object(w,'Codex') as client,patch.object(w.Run,'watch',return_value=('Done','ok')):
            c = client.return_value
            c.run_model = 'gpt-5.4-mini'
            c.start.return_value = 'saved'
            c.call.return_value = {'turn':{'id':'first'}}
            self.schedule(False)
            self.ws.active.execute()
            c.authenticate_paid.assert_called_once_with('sk-fake')
            self.assertEqual(c.call.call_args.args[1]['threadId'],'saved')
            self.assertEqual(job['lastSource'],'api')
            job.update(state='Queued')
            c.account_type.return_value = 'chatgpt'
            c.run_model = 'included-model'
            self.schedule(True)
            self.ws.active.execute()
            self.assertEqual(job['lastSource'],'codex')
            self.assertEqual(c.authenticate_paid.call_count,1)
            self.assertEqual(c.call.call_count,2)


class BillingTests(unittest.TestCase):
    @patch('api_usage.HTTPSConnection')
    def test_model_lookup_is_read_only(self, connection):
        reply = io.BytesIO(b'{"object":"model","id":"gpt-model"}')
        reply.status = 200
        connection.return_value.getresponse.return_value = reply
        self.assertEqual(api_usage.inspect_model('sk-fixture', 'ft:model'), 'verified')
        self.assertEqual(connection.call_args.args, ('api.openai.com',))
        connection.return_value.request.assert_called_once_with('GET', '/v1/models/ft%3Amodel',
                 headers={'Authorization':'Bearer sk-fixture', 'Accept':'application/json'})
        connection.return_value.close.assert_called_once()

    @patch('api_usage.HTTPSConnection')
    def test_no_redirects_raw_server_errors_or_key_echo(self, connection):
        for code, status in [(401,'rejected'),(403,'restricted'),(404,'missing'),(429,'limited'),
                             (302,'unavailable'),(500,'unavailable'),(200,'unavailable')]:
            response = io.BytesIO(b'sk-example-reflected')
            response.status = code
            connection.return_value.getresponse.return_value = response
            self.assertEqual(api_usage.inspect_model('sk-example-reflected','gpt-test'),status)
        connection.return_value.getresponse.side_effect = TimeoutError('sk-example-reflected')
        self.assertEqual(api_usage.inspect_model('sk-example-reflected','gpt-test'),'unavailable')
        self.assertEqual(connection.call_count,8)
        self.assertEqual(connection.return_value.close.call_count,8)

    def test_stop_clears_pending_model_check(self):
        with (tempfile.TemporaryDirectory() as tmp, patch.object(w, 'FILE', Path(tmp)/'queue.json'),
              patch.object(w, 'daemon') as background, patch.object(w, 'inspect_model') as lookup,
              patch.dict(w.os.environ, {'OPENAI_ADMIN_KEY':'','CUSTOM_CODEX_API_KEY':''})):
            ws = w.Workspace()
            ws.configure_api('test-model', 0, project_key='sk-fake')
            lookup.assert_not_called()
            results = []
            lookup.return_value = 'verified'
            ws.test_project_key('test-model',None,results.append)
            worker = background.call_args.args[0]
            ws.change(dict(op='stop'))
            worker()
            lookup.assert_not_called()
            self.assertEqual(results,['expired'])
            self.assertEqual(ws.view()['modelCheck'],'cleared')
            self.assertFalse(ws.view()['projectKey'])
            with self.assertRaises(ValueError):
                ws.test_project_key('test-model','sk-admin-fake',results.append)
            with self.assertRaises(ValueError):
                ws.test_project_key('test-model',None,results.append)

    @patch('api_usage.HTTPSConnection')
    def test_cost_pages_and_disconnect(self, connection):
        def page(amount, more):
            response = io.BytesIO(json.dumps({'data':[{'results':[{'amount':{
                'currency':'usd','value':amount}}]}], 'next_page':'next','has_more':more}).encode())
            response.status = 200
            return response
        connection.return_value.getresponse.side_effect = [page(2.5,True), page(1.25,False)]
        total = api_usage.read_costs('dummy',datetime(2026,12,30,tzinfo=timezone.utc))
        self.assertEqual(total,Decimal('3.75'))
        self.assertIn('page=next',connection.return_value.request.call_args.args[1])
        with patch.object(api_usage.os, 'environ', {}):
            account = api_usage.ApiUsage()
        account.report['spent'] = float(total)
        self.assertEqual(account.snapshot(10)['left'],6.25)
        self.assertEqual(account.snapshot(1)['left'],0)
        account.replace('')
        self.assertNotIn('left',account.snapshot(10))

    @patch('api_usage.HTTPSConnection')
    def test_credentials_error(self, connection):
        connection.return_value.getresponse.return_value.status = 401
        with self.assertRaisesRegex(ValueError,'Admin API key'):
            api_usage.read_costs('dummy',datetime.now(timezone.utc))


if __name__ == '__main__':
    unittest.main()
