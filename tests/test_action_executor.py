"""action_executor 纯函数单测（docs/动作执行引擎设计开发文档.md §八-1）"""
import sys
sys.path.insert(0, '/opt/core-http-bridge')
import action_executor as ae


class FakeRunner:
    """命令执行桩：按命令片段返回受控 (rc, output)，记录全部调用。"""
    def __init__(self, mapping, default=(0, '')):
        self.mapping = mapping
        self.default = default
        self.calls = []

    def __call__(self, command, timeout=None):
        self.calls.append(command)
        # ua-echo 中继把命令 base64 编码进 curl UA——解码后按原始命令匹配（语义等价）
        import re as _re, base64 as _b64
        if 'base64 -d' in command:
            m = _re.search(r'echo ([A-Za-z0-9+/=]+) \| base64 -d', command)
            if m:
                command = _b64.b64decode(m.group(1)).decode()
                self.calls.append('  [decoded] ' + command)
        for fragment, response in self.mapping.items():
            if fragment in command:
                return response
        return self.default


class FakeStep:
    def __init__(self, seq=1, action_name='DiscoverRemoteSystems',
                 params=None, source_ip='10.0.3.10', target_ip='10.0.1.20'):
        self.seq = seq
        self.action_name = action_name
        self.params = params or {}
        class _Node:
            def __init__(self, ip, subnet='ent', hostname='h'):
                self.ip, self.subnet, self.hostname = ip, subnet, hostname
        self.source_node = _Node(source_ip, 'contractor', 'kali')
        self.target_node = _Node(target_ip, 'ent', 'ent0')


def test_render_placeholders():
    out, missing = ae.render('nmap -sn {target_subnet}/24 && curl http://{target_ip}:{port}',
                             {'target_subnet': '10.0.1.0', 'target_ip': '10.0.1.20'})
    assert out == 'nmap -sn 10.0.1.0/24 && curl http://10.0.1.20:', out
    assert missing == ['port']                       # 未提供占位符留痕


def test_render_missing_is_blank_not_error():
    out, missing = ae.render('deploy {not_given}', {})
    assert out == 'deploy ' and missing == ['not_given']


def test_digest_truncates():
    text = '\n'.join(f'line{i}' for i in range(2000))
    d = ae.digest(text, limit=2048)
    assert len(d) <= 2048 + 40 and '截断' in d


def test_judge_forms():
    assert ae.judge('hosts up: 3', 'hosts up')
    assert ae.judge('open 22/tcp', 're:open \\d+/tcp')
    assert ae.judge('uid=0(root)', 'uid=0|(root)')
    assert not ae.judge('nothing here', 'uid=0')
    assert ae.judge('anything', '')                  # 空判据=恒真（Sleep 等）


def test_scan_artifacts_and_uid():
    out = 'echo ok\n__DRILL_ARTIFACT__:/tmp/pwn.sh\ndone\nuid=0(root) gid=0'
    assert ae.scan_artifacts(out) == ['/tmp/pwn.sh']
    assert ae.extract_uid(out) == 'uid=0(root)'
    assert ae.root_reached(out)


def test_root_reached_false():
    assert not ae.root_reached('uid=1000(www-data)')
    assert not ae.root_reached('')


def test_execute_plain_success_and_fail():
    entry = {'command_template': 'nmap -sn {target_subnet}/24',
             'success_judge': 'hosts up'}
    entry['success_judge'] = 're:[1-9][0-9]* hosts? up'
    runner = FakeRunner({'nmap': (0, 'Nmap done: 5 hosts up')})
    ctx = {}
    r = ae.execute_step(FakeStep(1, 'DiscoverRemoteSystems'), entry, ctx, runner)
    assert r.actual == ae.SUCCESS and 'hosts up' in r.stdout_digest
    assert r.exit_code == 0 and r.duration_sec >= 0

    runner2 = FakeRunner({'nmap': (0, '0 hosts up')})
    r2 = ae.execute_step(FakeStep(1, 'DiscoverRemoteSystems'), entry, ctx, runner2)
    assert r2.actual == ae.FAIL and r2.reason == '成功判据未满足'
    # 失败也是数据：exit_code/digest 照常捕获
    assert '0 hosts up' in r2.stdout_digest


def test_execute_placeholder_substitution_reaches_runner():
    entry = {'command_template': 'nmap -sV {target_ip}', 'success_judge': 'open'}
    runner = FakeRunner({}, default=(0, '22/tcp open'))
    ae.execute_step(FakeStep(2, 'ServiceDiscovery', params={'mode': 'aggressive'}), entry, {}, runner)
    assert runner.calls[-1] == 'nmap -sV 10.0.1.20'


def test_skip_if_root_hook():
    entry = {'command_template': 'run_exploit {target_ip}', 'success_judge': 'uid=0',
             'judge_hook': 'skip_if_root'}
    runner = FakeRunner({'run_exploit': (0, 'uid=0(root)')}, default=(0, 'uid=0(root)'))
    ctx = {'target_channel': {'exploit_id': 'csle-shellshock', 'target_ip': '10.0.1.20'}}
    r = ae.execute_step(FakeStep(4, 'PrivilegeEscalate'), entry, ctx, runner)
    assert r.actual == ae.SKIP and 'uid=0' in r.reason


def test_privesc_three_paths():
    entry = {'command_template': '', 'judge_hook': 'privesc',
             'enum_template': 'sudo -n -l'}
    # ① 已 root → SKIPPED
    # Tier0 经 ssh 通路查目标 uid=0 → SKIPPED
    r = ae.execute_step(FakeStep(4, 'PrivilegeEscalate'), entry, {},
                        FakeRunner({'sshpass' : (0, 'uid=0(root)'), "'id'" : (0, 'uid=0(root)')}))
    assert r.actual == ae.SKIP
    # ② 无向量（探针 rc=1）→ FAIL 带枚举摘要
    # 目标 uid=1000 + 探针失败 → FAIL 带枚举摘要
    r2 = ae.execute_step(FakeStep(4, 'PrivilegeEscalate'), entry, {},
                         FakeRunner({"'id'" : (0, 'uid=1000(victim)'), 'sudo -l' : (1, 'no sudo rules'), 'sudo -n -l': (1, '')}))
    assert r2.actual == ae.FAIL and '未发现可用提权向量' in r2.reason
    # ③ sudo-0426 向量成功
    runner3 = FakeRunner({
        "'id'" : (0, 'uid=1000(victim)'),
        'sudo -l': (0, 'User may run the following'),
        'sudo -n -l': (0, 'User may run the following'),
        'sudo -u#-1': (0, 'uid=0(root) gid=0(root)'),
    })
    r3 = ae.execute_step(FakeStep(4, 'PrivilegeEscalate'), entry, {}, runner3)
    assert r3.actual == ae.SUCCESS


def test_privesc_vector_fails_legally():
    entry = {'judge_hook': 'privesc', 'enum_template': 'sudo -n -l'}
    runner = FakeRunner({
        "'id'" : (0, 'uid=1000(victim)'),
        'sudo -l': (0, 'User may run the following'),
        'sudo -n -l': (0, 'User may run the following'),
        'sudo -u#-1': (1, 'user NOT in sudoers'),
    })
    r = ae.execute_step(FakeStep(4, 'PrivilegeEscalate'), entry, {}, runner)
    assert r.actual == ae.FAIL and '提权判据未满足' in r.reason


def test_deception_scan_empty_is_legal_fail():
    entry = {'command_template': 'nmap -sV {target_ip}', 'judge_hook': 'deception_scan'}
    r = ae.execute_step(FakeStep(3, 'DiscoverDeception'), entry, {},
                        FakeRunner({'nmap': (0, '')}))
    assert r.actual == ae.FAIL and '欺骗维度为空' in r.reason
    r2 = ae.execute_step(FakeStep(3, 'DiscoverDeception'), entry, {},
                         FakeRunner({'nmap': (0, '80/tcp open  banner=vsftpd 2.3.4 指纹=http')}))
    assert r2.actual == ae.SUCCESS


def test_degrade_probe_requires_drop():
    entry = {'command_template': 'kill_loop {target_ip}', 'judge_hook': 'degrade_probe'}
    ctx = {'placeholders': {'port': '80'},
           'target_channel': {'exploit_id': 'csle-shellshock', 'target_ip': '10.0.1.20'}}
    responses = {'curl': (0, '200'), 'kill_loop': (0, 'killed')}  # after 仍 200 → FAIL
    r = ae.execute_step(FakeStep(5, 'DegradeServices'), entry, ctx, FakeRunner(responses))
    assert r.actual == ae.FAIL and '未显示服务可用性下降' in r.reason


def test_sequence_halts_on_core_exploit_failure():
    """核心利用失败 → 终止，后续 SKIPPED 带 reason（docx：某步失败序列终止）"""
    steps = [FakeStep(1, 'Sleep', {}), FakeStep(2, 'ExploitRemoteService'), FakeStep(3, 'Withdraw')]
    entries = {
        'Sleep': {'command_template': 'sleep 0', 'success_judge': ''},
        'ExploitRemoteService': {'command_template': 'exploit', 'success_judge': 'FLAG{'},
        'Withdraw': {'command_template': 'cleanup', 'success_judge': ''},
    }
    runner = FakeRunner({'sleep': (0, ''), 'exploit': (1, 'no flag'), 'cleanup': (0, 'cleaned')})
    results = ae.execute_sequence(steps, lambda s: entries[s.action_name], {}, runner)
    assert [r.actual for r in results] == [ae.SUCCESS, ae.FAIL, ae.SKIP]
    assert results[2].reason == '前序失败被跳过（seq=2）'
    assert 'cleanup' not in ''.join(runner.calls)


def test_recon_and_privesc_failure_do_not_halt():
    """2026-12-01 演练修正：侦察类/提权失败不阻断——提权失败不等于无法影响服务"""
    steps = [FakeStep(1, 'DiscoverRemoteSystems'), FakeStep(2, 'PrivilegeEscalate'), FakeStep(3, 'Impact')]
    entries = {
        'DiscoverRemoteSystems': {'command_template': 'nmap', 'success_judge': 're:[1-9] hosts'},
        'PrivilegeEscalate': {'judge_hook': 'privesc'},
        'Impact': {'command_template': 'kill', 'success_judge': ''},
    }
    runner = FakeRunner({'nmap': (0, '0 hosts up'), "'id'": (1, 'no ssh'), 'sudo -l': (1, 'none'),
                         'kill': (0, 'killed')})
    ctx = {'target_channel': {'exploit_id': 'csle-shellshock', 'target_ip': 't'}}
    results = ae.execute_sequence(steps, lambda s: entries[s.action_name], ctx, runner)
    assert [r.actual for r in results] == [ae.FAIL, ae.FAIL, ae.SUCCESS]
    assert all(r.reason != '前序失败被跳过' for r in results)   # 无级联跳过


def test_unmapped_action_fails_legally():
    steps = [FakeStep(1, 'UnknownAction')]
    results = ae.execute_sequence(steps, lambda s: None, {}, FakeRunner({}))
    assert results[0].actual == ae.FAIL and '动作未配置映射' in results[0].reason


def test_cyborg_entries_activated_in_catalog():
    """M2：九条目在 catalog 中带 command_template（可执行态）；ExploitCsle* 可路由。"""
    import validation_actions as va
    record = va.catalog()
    for name in va.CYBORG_NAMES:
        entry = record['items'].get(name)
        assert entry and entry.get('command_template') is not None, name
        assert 'attck' in entry and 'expected_output' in entry, name
    # exploit_id 路由
    sel = va.route_exploit(record, 'csle-sqli')
    assert sel and '{target_ip}' in sel['command_template']
    assert va.route_exploit(record, 'not-exist') is None
    # 词表固定：ExploitCsle* 是内部选择器，不在九名词表
    assert 'ExploitCsleSqli' not in va.CYBORG_NAMES


def test_entry_for_resolver_shapes():
    import validation_actions as va
    record = va.catalog()
    merged, exploit_id = va.entry_for(record, 'ExploitRemoteService')
    assert exploit_id == ''            # 未带 params 时空串（路由层按空拒）
    assert merged.get('judge_hook') is None or isinstance(merged.get('judge_hook'), str)
    merged9, _ = va.entry_for(record, 'Sleep')
    assert merged9['command_template'] == 'sleep {duration}'


def test_post_exploit_requires_target_channel():
    """通道门禁：DS/Impact 无目标执行通道 → FAIL 且不在攻击机上执行（宿主误杀防线）。
    PrivilegeEscalate 走 ssh 凭据通路（向量自带目标上下文），不在此名单（2026-12-01）。"""
    entry = {'command_template': 'pkill -f apache2', 'judge_hook': None}
    ran = []
    runner = lambda cmd, timeout=None: (ran.append(cmd), (0, 'killed'))[1]
    for action in ('DegradeServices', 'Impact'):
        ctx = {}
        r = ae.execute_step(FakeStep(1, action), dict(entry, judge_hook=None), ctx, runner)
        assert r.actual == ae.FAIL and '目标无可用执行通道' in r.reason, action
        assert not ran, action + ' 不应在攻击机上执行'


def test_impact_probe_confirms_service_down():
    """设计 §五-8：Impact 经中继 kill+清状态，原始通道探活确认不通 → SUCCESS"""
    entry = {'command_template': 'pkill -f {service}', 'judge_hook': 'impact_probe'}
    ctx = {'target_channel': {'exploit_id': 'csle-shellshock', 'target_ip': '10.0.0.20'},
           'placeholders': {'port': '80'}}
    # 探活由 200 → 000（curl 连接失败） → SUCCESS
    seq = iter([(0, 'killed'), (7, '000')])
    r = ae.execute_step(FakeStep(5, 'Impact'), entry, ctx, lambda c, timeout=None: next(seq))
    assert r.actual == ae.SUCCESS, r
    # 探活仍 200 → FAIL（服务未停）
    seq2 = iter([(0, 'killed'), (0, '200')])
    r2 = ae.execute_step(FakeStep(5, 'Impact'), entry, ctx, lambda c, timeout=None: next(seq2))
    assert r2.actual == ae.FAIL and '服务未停止' in r2.reason


def test_impact_literal_judge_regressed():
    """回归防线：Impact 不得再用中文说明当判据（恒 FAIL 的设计偏离，2026-12-01 核查）"""
    import validation_actions as va
    e = va.catalog()['items']['Impact']
    assert e.get('judge_hook') == 'impact_probe'
    assert not re_search_cjk(e.get('success_judge', ''))


def re_search_cjk(text):
    import re
    return re.search(r'[一-鿿]', text)


def test_registered_artifacts_flow_into_withdraw():
    """§六-4 工件登记链：前步登记的 __DRILL_ARTIFACT__ 路径必须流入 Withdraw 清理命令"""
    calls=[]
    def runner(cmd, timeout=None):
        calls.append(cmd)
        return (0, 'ok\n__DRILL_ARTIFACT__:/tmp/x.php\n__DRILL_ARTIFACT__:/opt/tool\n') if 'upload' in cmd else (0, '')
    ctx={}
    class N: ip='10.0.0.20'
    class S:
        def __init__(s, seq, name, params): s.seq, s.action_name, s.params = seq, name, params; s.target_node=N(); s.source_node=N()
    ae.execute_step(S(1,'ExploitRemoteService',{}), {'command_template':'upload tool','success_judge':'ok'}, ctx, runner)
    ae.execute_step(S(2,'Withdraw',{'artifacts':[]}), {'command_template':'rm -f {artifacts}','success_judge':''}, ctx, runner)
    assert '/tmp/x.php' in calls[-1] and '/opt/tool' in calls[-1], calls[-1]


def test_timeout_is_fail_not_success():
    """§六-1：单步超时=FAIL rc=124，不进判据（Sleep 空判据恒真不得把超时判 SUCCESS）"""
    entry = {'command_template': 'sleep 400', 'success_judge': ''}
    runner = lambda cmd, timeout=None: (124, '[step timeout after 300s]')
    r = ae.execute_step(FakeStep(1, 'Sleep', {'duration': '400'}), entry, {}, runner)
    assert r.actual == ae.FAIL and r.exit_code == 124 and '超时' in r.reason
