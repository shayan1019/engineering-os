import hashlib, hmac, io, json, os, subprocess, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from observer import (HELLO_CONTEXT, LIVE_SECONDS, MAX_EVENTS, MAX_LINE, Cursor, Observer, observe_stdio, read_events, read_registry, workspace_digest)
class ObserverTest(unittest.TestCase):
    def test_projection_session_and_secret(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'.agents/evidence/tools'; p.mkdir(parents=True)
            (p/'s1.jsonl').write_text(json.dumps({'ts':'2026-01-01T00:00:00Z','session':'other','verdict':'DENY','reason':'secret-token-123','tool':'write'})+'\n')
            r=read_events(Path(t)); self.assertEqual(r['events'][0]['session'],'s1'); self.assertNotIn('secret-token-123',json.dumps(r))
    def test_unknown_not_fabricated(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'.agents/evidence/skills'; p.mkdir(parents=True)
            (p/'s2.jsonl').write_text('{"verdict":"SELECTED","skill":"safe-skill"}\n')
            e=read_events(Path(t))['events'][0]; self.assertEqual(e['verdict'],'UNKNOWN'); self.assertEqual(e['skill'],'safe-skill')
    def test_missing_registry(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(read_registry(Path(t))['HOSTS']['state'],'unavailable')
    def test_untrusted_values_not_exposed(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'.agents/evidence/tools'; p.mkdir(parents=True)
            (p/'s.jsonl').write_text(json.dumps({'action':'Bearer secret-token','tool':'safe-tool','duration_seconds':999999999})+'\n')
            e=read_events(Path(t))['events'][0]
            self.assertNotIn('action',e); self.assertNotIn('duration_seconds',e); self.assertEqual(e['tool'],'safe-tool')
    def test_registry_does_not_expose_values(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'registry'; p.mkdir()
            (p/'HOSTS.json').write_text(json.dumps({'hosts':[{'key':'secret-token'}]}))
            r=read_registry(Path(t)); self.assertNotIn('secret-token',json.dumps(r)); self.assertEqual(r['HOSTS']['counts']['hosts'],1)

class SkillCounterTest(unittest.TestCase):
    """Global and workspace catalogs are different scopes and must never share one counter."""
    def index(self, entries, collisions=()):
        with tempfile.TemporaryDirectory() as t:
            registry = Path(t) / "registry"; registry.mkdir()
            (registry / "SKILL_INDEX.json").write_text(json.dumps({
                "entries": entries, "collisions": list(collisions)}), encoding="utf-8")
            return read_registry(Path(t))["SKILL_INDEX"]["counters"]

    def entry(self, name, source, scope):
        return {"name": name, "source": source, "scope": scope, "sha256": "0" * 64}

    def test_global_workspace_unique_and_collisions_are_separate(self):
        entries = [self.entry(f"p{i}", "project-agents", "project") for i in range(210)]
        entries += [self.entry("p0", "global-claude", "user")] + [self.entry(f"g{i}", "global-claude", "user") for i in range(4)]
        entries += [self.entry("g9", "global-agents", "user")]
        counters = self.index(entries, [{"name": "p0", "kind": "INTENTIONAL_OVERRIDE"}, {"name": "x", "kind": "ACCIDENTAL_COLLISION"}])
        self.assertEqual(counters["workspace"], 210)
        self.assertEqual(counters["global"], 6)
        self.assertEqual(counters["entries"], 216)
        self.assertEqual(counters["unique"], 215)
        self.assertEqual(counters["collisions"], 2)
        self.assertEqual(counters["collisionKinds"], {"INTENTIONAL_OVERRIDE": 1, "ACCIDENTAL_COLLISION": 1})

    def test_host_loadable_is_unknown_with_a_reason_not_a_guess(self):
        counters = self.index([self.entry("a", "project-agents", "project")])
        self.assertIsNone(counters["hostLoadable"])
        self.assertTrue(counters["hostLoadableReason"])

    def test_missing_index_has_no_counters(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertNotIn("counters", read_registry(Path(t))["SKILL_INDEX"])


class InstalledIndexChoiceTest(unittest.TestCase):
    """The installed engine keeps one skill index per version and workspace; a small, newer scratch index must not
    stand for the real workspace."""
    def test_the_observed_workspaces_full_index_beats_a_newer_scratch_index(self):
        import hashlib, os, time
        with tempfile.TemporaryDirectory() as t:
            home = Path(t); engine = home / "versions" / "9.9.9-rc.1" / "engine"; engine.mkdir(parents=True)
            workspace = home / "real"; workspace.mkdir()
            folder = home / "state" / "skill-index"; folder.mkdir(parents=True)
            key = hashlib.sha256(os.path.normcase(os.path.abspath(str(workspace))).encode()).hexdigest()[:16]
            def write(name, count):
                entries = [{"name": f"s{i}", "source": "project-agents", "scope": "project", "sha256": "0" * 64} for i in range(count)]
                (folder / name).write_text(json.dumps({"count": count, "entries": entries, "collisions": []}), encoding="utf-8")
            write(f"9.9.9-rc.1-{key}.json", 211)
            time.sleep(0.05)
            write("9.9.9-rc.1-0000scratch000000.json", 6)
            chosen = read_registry(engine, [workspace])["SKILL_INDEX"]["counters"]
            self.assertEqual(chosen["entries"], 211)
            self.assertEqual(read_registry(engine)["SKILL_INDEX"]["counters"]["entries"], 211)


class StreamFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / 'eos-home'
        self.project = self.root / 'project-one'
        self.other = self.root / 'project-two'
        self.engine = self.root / 'engine'
        for path in (self.home, self.project, self.other, self.engine):
            path.mkdir()
        self.now = datetime(2026, 11, 28, 5, 0, 0, tzinfo=timezone.utc)
        self.observer = Observer(self.engine, self.home, [self.project])
        self.log = self.host_log(self.project)

    def host_log(self, project, session='session-a'):
        path = self.home / 'evidence' / 'nexus' / workspace_digest(project) / (session + '.jsonl')
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def row(self, kind, event_id=None, **fields):
        result = {
            'schema': 1, 'ts': self.now.isoformat(), 'kind': kind,
            'host': 'opencode', **fields,
        }
        if event_id:
            result['id'] = event_id
        return json.dumps(result).encode('utf8') + b'\n'

    @staticmethod
    def append(log, payload):
        with log.open('ab') as writer:
            writer.write(payload)


class ObserverStreamTest(StreamFixture):
    def test_discipline_receipt_requires_native_mechanism_and_content_hash(self):
        content_hash = "a" * 64
        self.append(self.log, b"".join([
            self.row("session.started"),
            self.row("discipline.injected", version="revision-2", mechanism="opencode-system-context"),
            self.row("discipline.injected", version="revision-2", content_sha256=content_hash,
                     mechanism="opencode-system-context", model="test-model"),
            self.row("discipline.injected", version="revision-2", content_sha256=content_hash,
                     mechanism="native-session-context"),
        ]))
        snapshot = self.observer.scan(self.now)
        events = [row for row in snapshot["events"] if row["family"] == "discipline"]
        self.assertEqual([(row["status"], row["content_sha256"], row["model"]) for row in events],
                         [("INJECTED", content_hash, "test-model")])

    def test_native_prompt_receipt_cannot_claim_injection(self):
        journal = self.host_log(self.project, "claude-resume")
        self.append(journal, self.row("session.started", host="claude") +
                    self.row("discipline.injected", host="claude", version="revision-3",
                             mechanism="native-prompt-context", content_sha256="b" * 64))
        events = [event for event in self.observer.scan(self.now)["events"]
                  if event["family"] == "discipline"]
        self.assertEqual([event["status"] for event in events], ["CONTEXT_EMITTED"])

    def test_native_skill_stages_and_host_only_fields(self):
        self.append(self.log, b''.join([
            self.row('session.started'),
            self.row('skill.selected', skill='code-quality', verdict='IN_USE'),
            self.row('skill.loaded', skill='code-quality'),
            self.row('skill.used', skill='code-quality'),
            self.row('skill.completed', skill='code-quality'),
            self.row('security.denied', reason='this is private', verdict='PASS'),
            self.row('model.reported', model='test-model', provider='test-provider',
                     input_tokens=0, output_tokens=15, cost=0.15, currency='USD',
                     reason='sk-ant-A1234567890ABCDEF', args={'key': 'secret'}),
            self.row('tool.completed', tool='read', model='sk-ant-A1234567890ABCDEF',
                     input_tokens=9999, output='secret', duration_seconds=0.5),
        ]))
        snap = self.observer.scan(self.now)
        self.assertEqual(snap['mode'], 'live')
        self.assertEqual({row['status'] for row in snap['events'] if row['family'] == 'skill'},
                         {'RECOMMENDED', 'LOADED', 'IN_USE', 'COMPLETED'})
        denied = next(row for row in snap['events'] if row['family'] == 'security')
        self.assertEqual(denied['verdict'], 'DENY')
        model = next(row for row in snap['events'] if row['family'] == 'model')
        self.assertEqual((model['input_tokens'], model['output_tokens'], model['cost']), (0, 15, 0.15))
        tool = next(row for row in snap['events'] if row['family'] == 'tool')
        self.assertEqual(tool['duration_seconds'], 0.5)
        self.assertNotIn('input_tokens', tool)
        rendered = json.dumps(snap)
        for secret in ('this is private', 'sk-ant-A1234567890ABCDEF', 'secret', 'session-a'):
            self.assertNotIn(secret, rendered)

    def test_lifecycle_stale_idle_ended_and_restart(self):
        self.append(self.log, self.row('session.started'))
        started = self.observer.scan(self.now)
        self.assertEqual(started['sessions'][0]['mode'], 'live')
        stale = self.observer.scan(self.now + timedelta(seconds=LIVE_SECONDS + 1))
        self.assertEqual(stale['sessions'][0]['mode'], 'stale')
        self.now += timedelta(seconds=LIVE_SECONDS + 2)
        self.append(self.log, self.row('session.idle'))
        self.assertEqual(self.observer.scan(self.now)['sessions'][0]['mode'], 'stale')
        self.append(self.log, self.row('session.resumed'))
        self.assertEqual(self.observer.scan(self.now)['sessions'][0]['mode'], 'live')
        self.append(self.log, self.row('session.ended'))
        fresh = Observer(self.engine, self.home, [self.project]).scan(self.now)
        self.assertEqual(fresh['sessions'][0]['mode'], 'disconnected')
        self.assertEqual(len(fresh['events']), 4)

    def test_a_working_session_without_heartbeats_stays_live(self):
        self.append(self.log, self.row('session.resumed'))
        self.now += timedelta(seconds=LIVE_SECONDS * 3)
        self.append(self.log, self.row('tool.started', tool='read'))
        self.assertEqual(self.observer.scan(self.now)['sessions'][0]['mode'], 'live')
        self.assertEqual(self.observer.scan(self.now + timedelta(seconds=LIVE_SECONDS + 1))['sessions'][0]['mode'], 'stale')
        self.append(self.log, self.row('session.ended', 'end', ts=(self.now + timedelta(seconds=1)).isoformat()))
        self.assertEqual(self.observer.scan(self.now + timedelta(seconds=2))['sessions'][0]['mode'], 'disconnected')

    def test_same_timestamp_order_and_gate_proof(self):
        self.append(self.log, b''.join([
            self.row('skill.selected', 'z-select', skill='code-quality'),
            self.row('skill.loaded', 'a-load', skill='code-quality'),
            self.row('gate.verified', 'b-missing', verdict='PASS'),
            self.row('gate.verified', 'c-verified', verdict='PASS', artifact_sha256='a' * 64),
        ]))
        snap = self.observer.scan(self.now)
        self.assertEqual([row['status'] for row in snap['events']], ['RECOMMENDED', 'LOADED', 'OBSERVED', 'REPORTED_PASS'])
        self.assertEqual(snap['events'][-1]['artifact_sha256'], 'a' * 64)

    def test_future_receipt_cannot_establish_live(self):
        receipt = (self.now + timedelta(days=1)).isoformat()
        self.append(self.log, self.row('session.started', ts=receipt))
        snap = self.observer.scan(self.now)
        self.assertEqual(snap['mode'], 'disconnected')
        self.assertIn('future_event', snap['issues'])

    def test_reader_carries_unread_live_records_to_next_poll(self):
        from collections import Counter
        first = self.row('session.started', 'first')
        second = self.row('tool.completed', 'second', tool='read')
        self.append(self.log, first + second)
        info = self.log.stat()
        cursor = Cursor((info.st_dev, info.st_ino))
        issues = Counter()
        rows, _ = cursor.lines(self.log, info, len(first) + 5, issues)
        self.assertEqual([json.loads(raw)['id'] for _, raw in rows], ['first'])
        rows, _ = cursor.lines(self.log, info, len(second), issues)
        self.assertEqual([json.loads(raw)['id'] for _, raw in rows], ['second'])
        self.assertEqual(issues['read_window_overrun'], 0)

    def test_live_receipts_survive_noisy_history_window(self):
        self.append(self.log, self.row('session.started', 'live') + self.row('query.routed', 'router'))
        self.observer.scan(self.now)
        self.now += timedelta(seconds=1)
        noise = self.host_log(self.project, 'other-session')
        self.append(noise, b''.join(self.row('tool.completed', f'noise-{i}', tool='read') for i in range(MAX_EVENTS + 10)))
        snap = self.observer.scan(self.now)
        self.assertTrue(any(row['kind'] == 'query.routed' for row in snap['events']))
        self.assertLessEqual(len(snap['events']), MAX_EVENTS)

    def test_project_and_host_session_isolation(self):
        registry = {'workspaces': [{'path': str(self.other), 'name': 'other-project'}]}
        (self.home / 'workspaces.json').write_text(json.dumps(registry), encoding='utf8')
        self.append(self.log, self.row('session.started', 'same-id'))
        self.append(self.host_log(self.other), self.row('session.started', 'same-id', host='claude'))
        snap = self.observer.scan(self.now)
        self.assertEqual(len(snap['projects']), 2)
        self.assertEqual(len(snap['sessions']), 2)
        self.assertEqual(len({row['project'] for row in snap['events']}), 2)
        self.assertEqual(len({row['session'] for row in snap['events']}), 2)
        self.assertEqual(len({row['id'] for row in snap['events']}), 2)

    def test_graphify_build_is_automatic_and_project_scoped(self):
        self.observer.explicit.append(self.other)
        folder = self.project / 'graphify-out'
        folder.mkdir()
        graph = folder / 'graph.json'
        graph.write_text('{"nodes":[],"links":[]}', encoding='utf8')
        os.utime(graph, (self.now.timestamp(), self.now.timestamp()))
        info = graph.stat()
        stamp = folder / '.graphify_build_state.json'
        data = {'scan_root': str(self.project), 'graph_size': info.st_size, 'graph_mtime_ns': info.st_mtime_ns}
        stamp.write_text(json.dumps(data), encoding='utf8')
        snap = self.observer.scan(self.now)
        first, second = snap['projects']
        self.assertEqual(first['graphify']['source'], 'graphify-build-state')
        self.assertEqual(first['graphify']['kind'], 'graph.reported')
        self.assertEqual(first['graphify']['project'], first['id'])
        self.assertNotIn('session', first['graphify'])
        self.assertIsNone(second['graphify'])
        self.assertEqual(snap['mode'], 'disconnected')
        self.assertFalse(snap['sessions'])
        self.assertNotIn(str(self.project), json.dumps(first['graphify']))
        graph.write_text('{"nodes":[1],"links":[]}', encoding='utf8')
        self.observer.refreshed = -float('inf')
        self.assertIsNone(self.observer.scan(self.now)['projects'][0]['graphify'])

    def test_declared_adapter_without_execution_contract_is_not_runtime(self):
        registry = self.engine / 'registry'
        registry.mkdir()
        (registry / 'ORCHESTRATORS.json').write_text(json.dumps({'providers': [
            {'id': 'ruflo', 'execution': {'protocol': None}},
            {'id': 'registered-worker', 'execution': {'protocol': 'eos-orchestrator/1'}},
        ]}), encoding='utf8')
        projected = self.observer.scan(self.now)['registries']['ORCHESTRATORS']
        self.assertEqual(projected['adapterOnly'], ['ruflo'])

    def test_unauthenticated_workspace_logs_cannot_establish_live_or_gate_pass(self):
        spoof = self.project / '.agents' / 'evidence' / 'nexus' / self.log.name
        spoof.parent.mkdir(parents=True)
        self.append(spoof, self.row('session.started'))
        self.append(spoof, self.row('gate.verified', verdict='PASS'))
        skill_log = spoof.parent.parent / 'skills' / self.log.name
        skill_log.parent.mkdir()
        self.append(skill_log, self.row('skill.used', skill='code-quality', verdict='USED'))
        snap = self.observer.scan(self.now)
        self.assertEqual(snap['mode'], 'stale')
        self.assertEqual([row['status'] for row in snap['events']], ['UNKNOWN'])
        self.assertNotIn('PASS', json.dumps(snap))

    def test_incremental_partial_dedup_and_replacement(self):
        payload = self.row('agent.started', 'agent-start', agent='reviewer')
        self.append(self.log, payload[:len(payload)//2])
        self.assertEqual(self.observer.scan(self.now)['events'], [])
        self.append(self.log, payload[len(payload)//2:])
        first = self.observer.scan(self.now)['events']
        self.assertEqual(len(first), 1)
        self.append(self.log, payload)
        self.assertEqual(self.observer.scan(self.now)['events'], first)
        moved = self.log.with_suffix('.old')
        self.log.rename(moved)
        self.append(self.log, self.row('agent.completed', 'agent-end', agent='reviewer'))
        rotated = self.observer.scan(self.now)
        self.assertEqual({row['status'] for row in rotated['events']}, {'ACTIVE', 'COMPLETED'})
        self.assertIn('log_reset', rotated['issues'])

    def test_bounds_and_loss_reporting(self):
        self.append(self.log, b'x' * (MAX_LINE + 2) + b'\n{invalid}\n')
        self.append(self.log, self.row('telemetry.loss', lost=7))
        snap = self.observer.scan(self.now)
        self.assertEqual(snap['issueCounts']['producer_loss'], 7)
        self.assertIn('malformed_event', snap['issues'])
        self.assertIn('oversized_event', snap['issues'])
        for index in range(3):
            self.append(self.log, b''.join(self.row('tool.completed', f'{index}-{n}', tool='read')
                                           for n in range(MAX_EVENTS // 2)))
            snap = self.observer.scan(self.now)
        self.assertEqual(len(snap['events']), MAX_EVENTS)
        self.assertIn('history_window_full', snap['issues'])

    def test_junction_or_symlink_sources_are_skipped(self):
        destination = self.root / 'elsewhere'
        destination.mkdir()
        redirected = self.project / '.agents'
        try:
            redirected.symlink_to(destination, target_is_directory=True)
        except OSError as error:
            self.skipTest(f'host prevents symbolic link test: {error.winerror if os.name == "nt" else error.errno}')
        payload = destination / 'evidence' / 'tools' / self.log.name
        payload.parent.mkdir(parents=True)
        self.append(payload, self.row('security.denied', verdict='DENY'))
        snap = self.observer.scan(self.now)
        self.assertFalse(snap['events'])
        self.assertIn('read_error', snap['issues'])

    def test_private_stdio_authentication_and_child_shutdown(self):
        token = bytes(range(32))
        expected = hmac.new(token, HELLO_CONTEXT, hashlib.sha256).hexdigest()
        child = subprocess.Popen(
            [sys.executable, '-B', '-u', str(Path(__file__).with_name('observer.py')),
             '--stdio', '--workspace', str(self.project), '--engine', str(self.engine),
             '--eos-home', str(self.home)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        with child:
            try:
                child.stdin.write(json.dumps({'type': 'hello', 'token': token.hex()}).encode('ascii') + b'\n')
                child.stdin.flush()
                greeting = json.loads(child.stdout.readline())
                self.assertEqual(greeting, {'schema': 1, 'type': 'hello', 'proof': expected})
                snap = json.loads(child.stdout.readline())
                self.assertEqual((snap['type'], snap['mode']), ('snapshot', 'disconnected'))
                child.stdin.close()
                self.assertEqual(child.wait(timeout=5), 0)
            finally:
                if child.poll() is None:
                    child.kill()

    def test_cli_hook_and_reader_agree_on_scope_and_projection(self):
        hook = Path(__file__).resolve().parents[1] / 'engine' / 'tools' / 'nexus_event.py'
        if not hook.is_file():
            self.skipTest('host adapter is not present in this observer package')
        env = {**os.environ, 'EOS_HOME': str(self.home), 'EOS_NEXUS_WORKSPACE': str(self.project)}
        base = {'session_id': 'test-host-session', 'cwd': str(self.project)}
        for event in (
            {**base, 'hook_event_name': 'SessionStart', 'model': 'native-model'},
            {**base, 'hook_event_name': 'PostToolUse', 'tool_name': 'Skill',
             'tool_use_id': 'skill-call', 'tool_input': {'skill': 'safe-skill', 'prompt': 'private-input'}},
            {**base, 'cwd': str(self.other), 'hook_event_name': 'SessionStart', 'model': 'out-of-scope-model'},
        ):
            subprocess.run([sys.executable, '-B', str(hook), 'claude'],
                           input=json.dumps(event).encode('utf8'), env=env, capture_output=True,
                           check=True, timeout=10)
        snap = self.observer.scan()
        self.assertEqual(len(snap['sessions']), 1)
        self.assertEqual(snap['sessions'][0]['host'], 'claude')
        self.assertEqual(snap['sessions'][0]['mode'], 'live')
        self.assertIn(('skill.loaded', 'LOADED'), [(row['kind'], row['status']) for row in snap['events']])
        self.assertNotIn('private-input', json.dumps(snap))
        self.assertNotIn('out-of-scope-model', json.dumps(snap))

    def test_invalid_greeting_has_no_output(self):
        outgoing = io.BytesIO()
        outcome = observe_stdio(self.observer, io.BytesIO(b'{"type":"hello","token":"bad"}\n'),
                                outgoing, 0.25)
        self.assertEqual(outcome, 2)
        self.assertEqual(outgoing.getvalue(), b'')


class MissionControlContractTest(StreamFixture):
    """Snapshot fields that feed the inventory cards, Skill Intelligence and the ledger panels."""

    def stats(self, snap, index=0):
        return snap['sessions'][index]['stats']

    def test_router_selection_is_never_loaded_without_host_evidence(self):
        self.append(self.log, b''.join([
            self.row('session.started'),
            self.row('skill.selected', skill='code-quality', reason='routing-map', task='review-task'),
            self.row('skill.selected', skill='other-skill'),
            self.row('skill.loaded', skill='other-skill', mechanism='native-skill-tool'),
            self.row('skill.rejected', skill='bad-skill', reason='not-installed'),
            self.row('skill.failed', skill='broken-skill', reason='this is prose, not a token'),
        ]))
        stats = self.stats(self.observer.scan(self.now))
        by_id = {row['id']: row for row in stats['skills']}
        self.assertEqual(by_id['code-quality']['state'], 'RECOMMENDED')
        self.assertNotIn('loaded', by_id['code-quality'])
        self.assertEqual(by_id['code-quality']['selected']['reason'], 'routing-map')
        self.assertEqual(by_id['code-quality']['selected']['task'], 'review-task')
        self.assertEqual(by_id['other-skill']['state'], 'LOADED')
        self.assertEqual(by_id['other-skill']['loaded']['mechanism'], 'native-skill-tool')
        self.assertEqual(by_id['bad-skill']['failure'], 'not-installed')
        self.assertEqual(by_id['broken-skill']['failure'], 'not-reported')
        self.assertEqual(stats['skillCounts'], {'RECOMMENDED': 1, 'LOADED': 1, 'REJECTED': 1, 'FAILED': 1})
        self.assertEqual(stats['skillTally'], {'selected': 2, 'loaded': 1, 'used': 0, 'completed': 0})
        self.assertEqual(stats['skillTotal'], 4)
        self.assertEqual([row['id'] for row in stats['skills']][:2], ['code-quality', 'other-skill'])
        self.assertNotIn('prose', json.dumps(stats))

    def test_agent_lifecycle_states_stay_distinct(self):
        self.append(self.log, b''.join([
            self.row('agent.selected', agent='reviewer'),
            self.row('agent.started', agent='tester'),
            self.row('agent.started', agent='builder'),
            self.row('tool.started', tool='read', agent='builder'),
            self.row('agent.started', agent='done-agent'),
            self.row('agent.completed', agent='done-agent'),
            self.row('agent.failed', agent='bad-agent', reason='tool-error'),
        ]))
        stats = self.stats(self.observer.scan(self.now))
        self.assertEqual(stats['agentCounts'], {'SELECTED': 1, 'STARTED': 1, 'RUNNING': 1, 'COMPLETED': 1, 'FAILED': 1})
        self.assertEqual({row['id']: row.get('failure') for row in stats['agents']}['bad-agent'], 'tool-error')

    def test_tool_mcp_gate_and_security_counters(self):
        self.append(self.log, b''.join([
            self.row('tool.started', tool='read'), self.row('tool.completed', tool='read'),
            self.row('tool.failed', tool='write'), self.row('tool.denied', tool='shell'),
            self.row('mcp.reported', server='graph', tool='query', connection_status='connected'),
            self.row('mcp.reported', server='docs', connection_status='failed'),
            self.row('gate.started', correlation='g1'), self.row('gate.started', correlation='g2'),
            self.row('gate.verified', verdict='PASS', artifact_sha256='b' * 64, correlation='g1'),
            self.row('gate.verified', verdict='PASS', correlation='g3'),
            self.row('security.allowed'), self.row('security.asked'), self.row('security.denied'),
            self.row('security.denied'),
        ]))
        stats = self.stats(self.observer.scan(self.now))
        self.assertEqual(stats['tools'], {'completed': 1, 'failed': 1, 'denied': 1, 'names': 4})
        self.assertEqual(stats['servers'], {'connected': 1, 'failed': 1})
        self.assertEqual(stats['serverCount'], 2)
        self.assertEqual(stats['gates'], {'RUNNING': 1, 'UNVERIFIED': 2})
        self.assertEqual(stats['security'], {'ALLOW': 1, 'ASK': 1, 'DENY': 2})

    def test_stream_counts_live_historical_rejected_and_pending(self):
        old = b''.join(self.row('tool.completed', f'old-{n}', tool='read') for n in range(3))
        self.append(self.log, old)
        first = self.observer.scan(self.now)['stream']
        self.assertEqual((first['processed'], first['historical'], first['live']), (3, 3, 0))
        self.append(self.log, self.row('tool.completed', 'new', tool='read') + b'{bad}\n' + self.row('bogus.kind'))
        second = self.observer.scan(self.now)['stream']
        self.assertEqual((second['processed'], second['historical'], second['live']), (4, 3, 1))
        self.assertEqual(second['rejected'], {'malformed_event': 1, 'unsupported_host_event': 1})
        self.assertEqual(second['pendingFiles'], 0)

    def test_stats_are_session_scoped_and_bounded(self):
        other = self.host_log(self.project, 'session-b')
        self.append(self.log, self.row('skill.selected', skill='only-a'))
        self.append(other, self.row('skill.loaded', skill='only-b'))
        snap = self.observer.scan(self.now)
        names = {tuple(row['id'] for row in session['stats']['skills']) for session in snap['sessions']}
        self.assertEqual(names, {('only-a',), ('only-b',)})
        self.append(self.log, b''.join(self.row('skill.discovered', skill=f'skill-{n}') for n in range(200)))
        snap = self.observer.scan(self.now)
        for session in snap['sessions']:
            self.assertLessEqual(len(session['stats']['skills']), 64)
            self.assertLessEqual(sum(session['stats']['skillCounts'].values()), 128)

    def test_registry_catalog_roster_and_engine_identity(self):
        registry = self.engine / 'registry'
        registry.mkdir()
        entries = [{'name': f'skill-{n:03d}', 'source': 'engine', 'scope': 'global', 'sha256': 'A' * 64}
                   for n in range(300)]
        (registry / 'SKILL_INDEX.json').write_text(json.dumps({'entries': entries}), encoding='utf8')
        (registry / 'AGENT_REGISTRY.json').write_text(json.dumps({'roles': [{'id': 'explorer'}]}), encoding='utf8')
        agents = self.engine / 'agents'
        agents.mkdir()
        (agents / 'chief-architect.md').write_text('x', encoding='utf8')
        snap = self.observer.scan(self.now)
        index = snap['registries']['SKILL_INDEX']
        self.assertEqual(len(index['items']), 300)
        self.assertEqual(index['catalog'][0], ['skill-000', 'engine', 'global', 'a' * 12])
        self.assertEqual(snap['registries']['AGENT_REGISTRY']['items'], ['chief-architect', 'explorer'])
        self.assertEqual(snap['engine']['layout'], 'source')

    def test_work_ledger_is_structural_and_privacy_safe(self):
        agents = self.project / '.agents'
        work = agents / 'evidence' / 'work' / 'proj'
        work.mkdir(parents=True)
        (work / 'objective.json').write_text(json.dumps({
            'kind': 'objective', 'status': 'open', 'task': 'SECRET-PRIVATE-PROMPT',
            'items': [{'text': 'private item', 'done': True}, {'text': 'private two', 'done': False}]}), encoding='utf8')
        (work / 'state.json').write_text(json.dumps({'status': 'blocked', 'task': 'SECRET-PRIVATE-PROMPT'}), encoding='utf8')
        gates = agents / 'evidence' / 'gates' / 'proj'
        gates.mkdir(parents=True)
        for index, verdict in enumerate(('PASS', 'FAIL')):
            (gates / f'gate-suite-{index}.json').write_text(json.dumps({
                'kind': 'quality_gate', 'verdict': verdict, 'suite': 'unit',
                'created_at': f'2026-11-28T04:0{index}:00Z'}), encoding='utf8')
        promotions = agents / 'evidence' / 'promotions' / 'proj'
        promotions.mkdir(parents=True)
        (promotions / 'promo-x.json').write_text(json.dumps({'kind': 'promotion', 'label': 'rc1'}), encoding='utf8')
        decisions = agents / 'evidence' / 'decisions' / 'proj'
        decisions.mkdir(parents=True)
        (decisions / 'edr-abc12345.json').write_text(json.dumps({'state': 'approved'}), encoding='utf8')
        (agents / 'backups' / 'baseline_2026-11-01').mkdir(parents=True)
        (agents / 'registry').mkdir(parents=True)
        (agents / 'registry' / 'PROJECT_PROFILES.json').write_text(
            json.dumps({'profiles': [{'id': 'self', 'path': '.', 'risk': 'strict'}]}), encoding='utf8')
        snap = self.observer.scan(self.now)
        ledger = snap['projects'][0]['ledger']
        self.assertEqual((ledger['hub'], ledger['strict']), ('NO', 'STRICT'))
        self.assertEqual(ledger['objectives']['open'], 1)
        self.assertEqual(ledger['objectives']['inProgress'], 1)
        self.assertEqual(ledger['objectives']['blocked'], 1)
        self.assertEqual(ledger['objectives']['current'], {'items': 2, 'done': 1, 'workState': 'blocked'})
        self.assertEqual(ledger['gates']['verdicts'], {'PASS': 1, 'FAIL': 1})
        self.assertTrue(ledger['gates']['recordedOnly'])
        self.assertEqual(ledger['promotions']['total'], 1)
        self.assertEqual(ledger['review'], {'states': {'approved': 1}, 'total': 1})
        self.assertEqual(ledger['recovery']['baselines'], 1)
        self.assertEqual(ledger['recovery']['latest'], 'baseline_2026-11-01')
        rendered = json.dumps(snap)
        self.assertNotIn('SECRET-PRIVATE-PROMPT', rendered)
        self.assertNotIn('private item', rendered)

    def test_gate_pass_counts_only_with_matching_on_disk_artifact(self):
        import hashlib
        gates = self.project / '.agents' / 'evidence' / 'gates' / 'proj'
        gates.mkdir(parents=True)
        artifact = gates / 'gate-unit-1.json'
        artifact.write_text(json.dumps({'kind': 'quality_gate', 'verdict': 'PASS'}), encoding='utf8')
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        self.append(self.log, b''.join([
            self.row('gate.verified', verdict='PASS', artifact_sha256=digest, correlation='real'),
            self.row('gate.verified', verdict='PASS', artifact_sha256='d' * 64, correlation='forged'),
        ]))
        snap = self.observer.scan(self.now)
        self.assertEqual(snap['sessions'][0]['stats']['gates'], {'PASS': 1, 'UNVERIFIED': 1})
        self.assertEqual(sorted(row['status'] for row in snap['events']), ['PASS', 'REPORTED_PASS'])

    def test_gate_start_after_fail_or_with_older_timestamp_cannot_replace_result(self):
        later = (self.now + timedelta(seconds=1)).isoformat()
        older = (self.now - timedelta(seconds=5)).isoformat()
        self.append(self.log, self.row('gate.verified', verdict='FAIL', correlation='g') +
                    self.row('gate.started', correlation='g', ts=later) +
                    self.row('gate.verified', verdict='BLOCKED', correlation='h') +
                    self.row('gate.started', correlation='h', ts=older))
        gates = self.observer.scan(self.now + timedelta(seconds=2))['sessions'][0]['stats']['gates']
        self.assertEqual(gates, {'FAIL': 1, 'BLOCKED': 1})

    def test_unverified_pass_keeps_its_timestamp_against_older_start(self):
        older = (self.now - timedelta(seconds=5)).isoformat()
        self.append(self.log, self.row('gate.verified', verdict='PASS', artifact_sha256='a' * 64, correlation='p') +
                    self.row('gate.started', correlation='p', ts=older))
        self.assertEqual(self.observer.scan(self.now)['sessions'][0]['stats']['gates'], {'UNVERIFIED': 1})

    def gate_artifact(self, name, verdict, kind='quality_gate', folder='proj'):
        directory = self.project / '.agents' / 'evidence' / 'gates' / folder
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name
        path.write_text(json.dumps({'kind': kind, 'verdict': verdict, 'suite': 'unit', 'name': name}), encoding='utf8')
        import hashlib
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def test_on_disk_fail_artifact_does_not_verify_a_reported_pass(self):
        failed = self.gate_artifact('gate-unit-1.json', 'FAIL')
        blocked = self.gate_artifact('gate-unit-2.json', 'BLOCKED')
        self.append(self.log, self.row('gate.verified', verdict='PASS', artifact_sha256=failed, correlation='a') +
                    self.row('gate.verified', verdict='PASS', artifact_sha256=blocked, correlation='b'))
        snap = self.observer.scan(self.now)
        self.assertEqual(snap['sessions'][0]['stats']['gates'], {'UNVERIFIED': 2})
        self.assertEqual({row['status'] for row in snap['events']}, {'REPORTED_PASS'})

    def test_real_producer_uppercase_digest_matches_case_insensitively(self):
        """The producer (nexus_event.observe_gate) reports quality_gate.sha256_file: uppercase SHA-256 of the raw bytes."""
        tools = Path(__file__).resolve().parents[1] / 'engine' / 'tools'
        if not (tools / 'quality_gate.py').is_file():
            self.skipTest('engine tools are not present')
        sys.path.insert(0, str(tools))
        try:
            import quality_gate
            digest = quality_gate.sha256_file(str(self.project / '.agents' / 'evidence' / 'gates' / 'proj' / 'gate-unit-1.json')
                                              if self.gate_artifact('gate-unit-1.json', 'PASS') else '')
        finally:
            sys.path.remove(str(tools))
        self.assertEqual(digest, digest.upper())
        self.append(self.log, self.row('gate.verified', verdict='PASS', artifact_sha256=digest, correlation='real'))
        self.assertEqual(self.observer.scan(self.now)['sessions'][0]['stats']['gates'], {'PASS': 1})

    def test_artifact_beyond_the_per_folder_window_is_unverified(self):
        from observer import MAX_LEDGER_FILES
        oldest = self.gate_artifact('gate-old-0.json', 'PASS')
        old = self.project / '.agents' / 'evidence' / 'gates' / 'proj' / 'gate-old-0.json'
        os.utime(old, (1_000_000_000, 1_000_000_000))
        for n in range(MAX_LEDGER_FILES):
            self.gate_artifact(f'gate-new-{n}.json', 'PASS' if n % 2 else 'FAIL')
        self.append(self.log, self.row('gate.verified', verdict='PASS', artifact_sha256=oldest, correlation='old'))
        self.assertEqual(self.observer.scan(self.now)['sessions'][0]['stats']['gates'], {'UNVERIFIED': 1})

    def test_gate_from_another_workspace_or_home_does_not_verify(self):
        digest = self.gate_artifact('gate-unit-1.json', 'PASS', folder='proj')
        elsewhere = self.home / 'evidence' / 'gates' / 'proj'
        elsewhere.mkdir(parents=True)
        (elsewhere / 'gate-x.json').write_text(json.dumps({'kind': 'quality_gate', 'verdict': 'PASS', 'n': 1}), encoding='utf8')
        import hashlib
        home_digest = hashlib.sha256((elsewhere / 'gate-x.json').read_bytes()).hexdigest()
        self.append(self.log, self.row('gate.verified', verdict='PASS', artifact_sha256=home_digest, correlation='h') +
                    self.row('gate.verified', verdict='PASS', artifact_sha256=digest, correlation='w'))
        self.assertEqual(self.observer.scan(self.now)['sessions'][0]['stats']['gates'], {'PASS': 1, 'UNVERIFIED': 1})

    def test_started_agent_is_not_running_from_context_events(self):
        self.append(self.log, self.row('agent.started', agent='a') + self.row('skill.selected', skill='s', agent='a')
                    + self.row('context.resolved', agent='a'))
        self.assertEqual(self.observer.scan(self.now)['sessions'][0]['stats']['agentCounts'], {'STARTED': 1})

    def test_path_like_model_identifiers_are_rejected(self):
        self.append(self.log, self.row('model.reported', model='Users/name/x') + self.row('model.reported', model='vendor/model-1'))
        self.assertEqual(self.observer.scan(self.now)['sessions'][0]['stats']['model'], 'vendor/model-1')
        self.assertNotIn('Users/name', json.dumps(self.observer.scan(self.now)))

    def test_snapshot_is_capped_below_the_ui_limit(self):
        from observer import MAX_SNAPSHOT, fit_snapshot
        events = [{'id': f'{n}', 'pad': 'x' * 400} for n in range(1000)]
        sessions = [{'id': 's', 'lastSeen': '2026-01-01T00:00:00Z', 'stats': {'pad': 'y' * 2_000_000}}]
        result = fit_snapshot({'events': events, 'sessions': sessions, 'issues': [], 'issueCounts': {}})
        self.assertLessEqual(len(json.dumps(result)), MAX_SNAPSHOT)
        self.assertIn('snapshot_truncated', result['issues'])
        self.assertEqual(len(result['events']), 1000)  # oversized stats were the cause, so events are kept
        self.assertNotIn('stats', result['sessions'][0])
        small = {'events': [], 'sessions': [], 'issues': [], 'issueCounts': {}}
        self.assertIs(fit_snapshot(small), small)

    def test_missing_ledger_sources_are_unknown_not_zero(self):
        ledger = self.observer.scan(self.now)['projects'][0]['ledger']
        self.assertIsNone(ledger['objectives'])
        self.assertIsNone(ledger['gates'])
        self.assertIsNone(ledger['recovery']['baselines'])
        self.assertEqual(ledger['strict'], 'UNREGISTERED')


if __name__ == '__main__':
    unittest.main()
