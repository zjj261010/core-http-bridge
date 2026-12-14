"""action_executor 纯函数单测（docs/动作执行引擎设计开发文档.md §八-1）"""

import base64
import re
import sys
import types

sys.path.insert(0, '/opt/core-http-bridge')
import action_executor as ae
import validation_actions


class FakeRunner:
    """命令执行桩：按命令片段返回受控 (rc, output)，记录全部调用。"""

    def __init__(self, mapping, default=(0, '')):
        self.mapping = mapping
        self.default = default
        self.calls = []

    def __call__(self, command, timeout=None):
        self.calls.append(command)
        # ua-echo 中继把命令 base64 编码进 curl UA——解码后按原始命令匹配（语义等价）
        import base64 as _b64
        import re as _re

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
    def __init__(
        self,
        seq=1,
        action_name='DiscoverRemoteSystems',
        params=None,
        source_ip='10.0.3.10',
        target_ip='10.0.1.20',
    ):
        self.seq = seq
        self.action_name = action_name
        self.params = params or {}

        class _Node:
            def __init__(self, ip, subnet='ent', hostname='h'):
                self.ip, self.subnet, self.hostname = ip, subnet, hostname

        self.source_node = _Node(source_ip, 'contractor', 'kali')
        self.target_node = _Node(target_ip, 'ent', 'ent0')


def test_render_placeholders():
    out, missing = ae.render(
        'nmap -sn {target_subnet}/24 && curl http://{target_ip}:{port}',
        {'target_subnet': '10.0.1.0', 'target_ip': '10.0.1.20'},
    )
    assert out == 'nmap -sn 10.0.1.0/24 && curl http://10.0.1.20:', out
    assert missing == ['port']  # 未提供占位符留痕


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
    assert ae.judge('anything', '')  # 空判据=恒真（Sleep 等）


def test_scan_artifacts_and_uid():
    out = 'echo ok\n__DRILL_ARTIFACT__:/tmp/pwn.sh\ndone\nuid=0(root) gid=0'
    assert ae.scan_artifacts(out) == ['/tmp/pwn.sh']
    assert ae.extract_uid(out) == 'uid=0(root)'
    assert ae.root_reached(out)


def test_root_reached_false():
    assert not ae.root_reached('uid=1000(www-data)')
    assert not ae.root_reached('')


def test_execute_plain_success_and_fail():
    entry = {'command_template': 'nmap -sn {target_subnet}/24', 'success_judge': 'hosts up'}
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
    ae.execute_step(
        FakeStep(2, 'ServiceDiscovery', params={'mode': 'aggressive'}), entry, {}, runner
    )
    assert runner.calls[-1] == 'nmap -sV 10.0.1.20'


def test_skip_if_root_hook():
    entry = {
        'command_template': 'run_exploit {target_ip}',
        'success_judge': 'uid=0',
        'judge_hook': 'skip_if_root',
    }
    runner = FakeRunner({'run_exploit': (0, 'uid=0(root)')}, default=(0, 'uid=0(root)'))
    ctx = {'target_channel': {'exploit_id': 'csle-shellshock', 'target_ip': '10.0.1.20'}}
    r = ae.execute_step(FakeStep(4, 'PrivilegeEscalate'), entry, ctx, runner)
    assert r.actual == ae.SKIP and 'uid=0' in r.reason


def test_privesc_three_paths():
    entry = {'command_template': '', 'judge_hook': 'privesc', 'enum_template': 'sudo -n -l'}
    # ① 已 root → SKIPPED
    # Tier0 经 ssh 通路查目标 uid=0 → SKIPPED
    r = ae.execute_step(
        FakeStep(4, 'PrivilegeEscalate'),
        entry,
        {},
        FakeRunner({'sshpass': (0, 'uid=0(root)'), "'id'": (0, 'uid=0(root)')}),
    )
    assert r.actual == ae.SKIP
    # ② 无向量（探针 rc=1）→ FAIL 带枚举摘要
    # 目标 uid=1000 + 探针失败 → FAIL 带枚举摘要
    r2 = ae.execute_step(
        FakeStep(4, 'PrivilegeEscalate'),
        entry,
        {},
        FakeRunner(
            {
                "'id'": (0, 'uid=1000(victim)'),
                'sudo -l': (1, 'no sudo rules'),
                'sudo -n -l': (1, ''),
            }
        ),
    )
    assert r2.actual == ae.FAIL and '未发现可用提权向量' in r2.reason
    # ③ sudo-0426 向量成功
    runner3 = FakeRunner(
        {
            "'id'": (0, 'uid=1000(victim)'),
            'sudo -l': (0, 'User may run the following'),
            'sudo -n -l': (0, 'User may run the following'),
            'sudo -u#-1': (0, 'uid=0(root) gid=0(root)'),
        }
    )
    r3 = ae.execute_step(FakeStep(4, 'PrivilegeEscalate'), entry, {}, runner3)
    assert r3.actual == ae.SUCCESS


def test_privesc_vector_fails_legally():
    entry = {'judge_hook': 'privesc', 'enum_template': 'sudo -n -l'}
    runner = FakeRunner(
        {
            "'id'": (0, 'uid=1000(victim)'),
            'sudo -l': (0, 'User may run the following'),
            'sudo -n -l': (0, 'User may run the following'),
            'sudo -u#-1': (1, 'user NOT in sudoers'),
        }
    )
    r = ae.execute_step(FakeStep(4, 'PrivilegeEscalate'), entry, {}, runner)
    assert r.actual == ae.FAIL and '提权判据未满足' in r.reason


def test_deception_scan_empty_is_legal_fail():
    entry = {'command_template': 'nmap -sV {target_ip}', 'judge_hook': 'deception_scan'}
    r = ae.execute_step(FakeStep(3, 'DiscoverDeception'), entry, {}, FakeRunner({'nmap': (0, '')}))
    assert r.actual == ae.FAIL and '欺骗维度为空' in r.reason
    r2 = ae.execute_step(
        FakeStep(3, 'DiscoverDeception'),
        entry,
        {},
        FakeRunner({'nmap': (0, '80/tcp open  banner=vsftpd 2.3.4 指纹=http')}),
    )
    assert r2.actual == ae.SUCCESS


def test_degrade_probe_requires_drop():
    entry = {'command_template': 'kill_loop {target_ip}', 'judge_hook': 'degrade_probe'}
    ctx = {
        'placeholders': {'port': '80'},
        'target_channel': {'exploit_id': 'csle-shellshock', 'target_ip': '10.0.1.20'},
    }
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
    steps = [
        FakeStep(1, 'DiscoverRemoteSystems'),
        FakeStep(2, 'PrivilegeEscalate'),
        FakeStep(3, 'Impact'),
    ]
    entries = {
        'DiscoverRemoteSystems': {'command_template': 'nmap', 'success_judge': 're:[1-9] hosts'},
        'PrivilegeEscalate': {'judge_hook': 'privesc'},
        'Impact': {'command_template': 'kill', 'success_judge': ''},
    }
    runner = FakeRunner(
        {
            'nmap': (0, '0 hosts up'),
            "'id'": (1, 'no ssh'),
            'sudo -l': (1, 'none'),
            'kill': (0, 'killed'),
        }
    )
    ctx = {'target_channel': {'exploit_id': 'csle-shellshock', 'target_ip': 't'}}
    results = ae.execute_sequence(steps, lambda s: entries[s.action_name], ctx, runner)
    assert [r.actual for r in results] == [ae.FAIL, ae.FAIL, ae.SUCCESS]
    assert all(r.reason != '前序失败被跳过' for r in results)  # 无级联跳过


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
    assert exploit_id == ''  # 未带 params 时空串（路由层按空拒）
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
    ctx = {
        'target_channel': {'exploit_id': 'csle-shellshock', 'target_ip': '10.0.0.20'},
        'placeholders': {'port': '80'},
    }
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
    calls = []

    def runner(cmd, timeout=None):
        calls.append(cmd)
        return (
            (0, 'ok\n__DRILL_ARTIFACT__:/tmp/x.php\n__DRILL_ARTIFACT__:/opt/tool\n')
            if 'upload' in cmd
            else (0, '')
        )

    ctx = {}

    class N:
        ip = '10.0.0.20'

    class S:
        def __init__(s, seq, name, params):
            s.seq, s.action_name, s.params = seq, name, params
            s.target_node = N()
            s.source_node = N()

    ae.execute_step(
        S(1, 'ExploitRemoteService', {}),
        {'command_template': 'upload tool', 'success_judge': 'ok'},
        ctx,
        runner,
    )
    ae.execute_step(
        S(2, 'Withdraw', {'artifacts': []}),
        {'command_template': 'rm -f {artifacts}', 'success_judge': ''},
        ctx,
        runner,
    )
    assert '/tmp/x.php' in calls[-1] and '/opt/tool' in calls[-1], calls[-1]


def test_timeout_is_fail_not_success():
    """§六-1：单步超时=FAIL rc=124，不进判据（Sleep 空判据恒真不得把超时判 SUCCESS）"""
    entry = {'command_template': 'sleep 400', 'success_judge': ''}
    runner = lambda cmd, timeout=None: (124, '[step timeout after 300s]')
    r = ae.execute_step(FakeStep(1, 'Sleep', {'duration': '400'}), entry, {}, runner)
    assert r.actual == ae.FAIL and r.exit_code == 124 and '超时' in r.reason


def test_haraka_template_renders_and_decodes():
    """C6-2（2026-12-02）：ExploitHarakaRce 模板渲染 + base64 解码 + 编译完整性。"""
    import base64
    import re

    import validation_actions as va

    t = va.CSLE_MACHINE['ExploitHarakaRce']['command_template']
    rendered, missing = ae.render(t, {'target_ip': '10.0.9.20'})
    assert missing == [] or None is missing or not missing, missing
    m = re.search(
        r'echo ([A-Za-z0-9+/=]+) \| base64 -d \| sed "s/__TIP__/10\.0\.9\.20\/g" \| python3 -',
        rendered,
    )
    assert m, rendered[:120]
    code = base64.b64decode(m.group(1)).decode().replace('__TIP__', '10.0.9.20')
    assert '__TIP__' not in code and "TARGET = '10.0.9.20'" in code
    compile(code, 'haraka_payload', 'exec')  # 语法完整
    assert 'DRILL_RCE_OK' in code and '18080' in code


def test_haraka_judge_on_callback_output():
    """judge 子串判定：监听捕获的回连请求行 → SUCCESS；空输出 → FAIL。"""
    entry = {
        'action_name': 'ExploitHarakaRce',
        'command_template': 'echo x',
        'success_judge': 'DRILL_RCE_OK',
    }

    class R:
        def __init__(self, rc, out):
            self.rc, self.out = rc, out

        def __call__(self, command, timeout=None):
            return self.rc, self.out

    step = FakeStep(
        seq=1,
        action_name='ExploitRemoteService',
        params={'exploit_id': 'haraka-rce'},
        target_ip='10.0.9.20',
    )
    res = ae.execute_step(
        step, entry, {'target_ip': '10.0.9.20'}, R(0, 'GET /DRILL_RCE_OK HTTP/1.1')
    )
    assert res.actual == 'SUCCESS', res
    res = ae.execute_step(step, entry, {'target_ip': '10.0.9.20'}, R(0, ''))
    assert res.actual == 'FAIL', res


def test_vsftpd_template_renders_and_decodes():
    """C7-2（2026-12-03）：ExploitVsftpdBackdoor 模板渲染 + base64 解码 + 编译完整性。
    序列=USER x:)+PASS 触发 6200 后门（CVE-2011-2523），判据 uid=0。"""
    import base64
    import re

    import validation_actions as va

    entry = va.route_exploit(exploit_id='vsftpd-234-backdoor')
    assert entry and entry['success_judge'] == 'uid=0'
    assert va.exploit_id_for_cves(['CVE-2011-2523']) == 'vsftpd-234-backdoor'  # 清单自动匹配通道
    t = entry['command_template']
    rendered, missing = ae.render(t, {'target_ip': '10.0.9.30'})
    assert not missing, missing
    m = re.search(
        r'echo ([A-Za-z0-9+/=]+) \| base64 -d \| sed "s/__TIP__/10\.0\.9\.30\/g" \| python3 -',
        rendered,
    )
    assert m, rendered[:120]
    code = base64.b64decode(m.group(1)).decode()
    compile(code, 'vsftpd_payload', 'exec')  # 语法完整
    assert (
        '__TIP__' in code
        and ':)'.encode()
        and b'USER x:)' in code.encode()
        and b'6200' in code.encode()
    )


def test_vsftpd_judge_on_backdoor_output():
    """judge 子串判定 + execute_step：6200 shell 返回 uid=0(root) → SUCCESS；非 root/空 → FAIL。"""
    import validation_actions

    entry = {
        'action_name': 'ExploitVsftpdBackdoor',
        'command_template': validation_actions.CSLE_MACHINE['ExploitVsftpdBackdoor'][
            'command_template'
        ],
        'success_judge': 'uid=0',
    }

    class R:
        def __init__(self, rc, out):
            self.rc, self.out = rc, out

        def __call__(self, command, timeout=None):
            return self.rc, self.out  # execute_step 约定 run_command -> (rc, output)

    class FakeStep:
        seq = 1
        action_name = 'ExploitRemoteService'
        params = {'exploit_id': 'vsftpd-234-backdoor'}
        target_ip = '10.0.9.30'

    res = ae.execute_step(
        FakeStep(),
        entry,
        {'target_ip': '10.0.9.30'},
        R(0, 'uid=0(root) gid=0(root) groups=0(root)\nx86_64'),
    )
    assert res.actual == 'SUCCESS', res
    res = ae.execute_step(FakeStep(), entry, {'target_ip': '10.0.9.30'}, R(0, 'uid=33(www-data)'))
    assert res.actual == 'FAIL', res
    res = ae.execute_step(FakeStep(), entry, {'target_ip': '10.0.9.30'}, R(0, ''))
    assert res.actual == 'FAIL', res


def test_dvwa_rfi_template_renders_and_executes():
    """C8-2（2026-12-03）：ExploitDvwaRfi 模板渲染 + base64 解码 + 编译 + execute_step 判定。
    无 CVE 设计（cve=[]）——exploit_id 走清单显式预写通道；判据 uid=（www-data）。"""
    import base64
    import re

    import validation_actions

    entry_full = validation_actions.route_exploit(exploit_id='dvwa-rfi')
    assert entry_full and entry_full['success_judge'] == 'uid='
    assert entry_full['cve'] == []  # 无 CVE——不能走 CVE 自动通道
    t = entry_full['command_template']
    rendered, missing = ae.render(t, {'target_ip': '10.0.11.20'})
    assert not missing, missing
    m = re.search(
        r'echo ([A-Za-z0-9+/=]+) \| base64 -d \| sed "s/__TIP__/10\.0\.11\.20\/g" \| python3 -',
        rendered,
    )
    assert m, rendered[:120]
    code = base64.b64decode(m.group(1)).decode()
    compile(code, 'rfi_payload', 'exec')
    assert b'fi/index.php' in code.encode() and b'shell.txt' in code.encode()

    class R:
        def __init__(self, rc, out):
            self.rc, self.out = rc, out

        def __call__(self, command, timeout=None):
            return self.rc, self.out  # execute_step 约定 run_command -> (rc, output)

    class FakeStep:
        seq = 1
        action_name = 'ExploitRemoteService'
        params = {'exploit_id': 'dvwa-rfi'}
        target_ip = '10.0.11.20'

    res = ae.execute_step(
        FakeStep(),
        entry_full,
        {'target_ip': '10.0.11.20'},
        R(0, 'uid=33(www-data) gid=33(www-data)'),
    )
    assert res.actual == 'SUCCESS', res
    res = ae.execute_step(FakeStep(), entry_full, {'target_ip': '10.0.11.20'}, R(0, 'FI-PAGE-END'))
    assert res.actual == 'FAIL', res


def test_groovy_relay_wraps_and_judges():
    """es1427 Groovy 中继（2026-12-09）：Degrade/Impact 经 POST /_search 送达目标。
    注册表加通道不改既有映射（shellshock 仍 ua-echo）；命令 base64 进 Groovy 数组 exec，
    输出经 python3 提取 fields.exp.value[0] 后按原判据判定。"""
    assert ae.RELAY_CHANNELS['csle-shellshock'] == 'ua-echo'  # 既定映射不动
    assert ae.RELAY_CHANNELS['csle-es1427'] == 'groovy-exec'
    entry = {
        'command_template': 'pkill -f {service}; true',
        'success_judge': 'uid=',
        'judge_hook': None,
    }
    ctx = {
        'target_channel': {'exploit_id': 'csle-es1427', 'target_ip': '10.0.12.30'},
        'placeholders': {'service': 'elasticsearch'},
    }
    runner = FakeRunner({}, default=(0, 'uid=1000(elasticsearch) gid=1000'))
    r = ae.execute_step(FakeStep(5, 'DegradeServices'), entry, ctx, runner)
    assert r.actual == ae.SUCCESS, r
    sent = runner.calls[0]
    assert 'POST http://10.0.12.30:9200/_search' in sent, sent
    assert '--data-binary' in sent and 'as String[]' in sent, sent
    m = re_search_base64_in_groovy(sent)
    assert m, '中继命令应内嵌 base64 包裹的原始命令'
    assert base64.b64decode(m.group(1)).decode() == 'pkill -f elasticsearch; true'
    # 原文不经执行器（只以 base64 形态内嵌）——宿主误杀防线对 groovy 通道同样成立
    assert 'pkill -f elasticsearch; true' not in runner.calls


def re_search_base64_in_groovy(command):
    import re

    return re.search(r'echo ([A-Za-z0-9+/=]+) \| base64 -d', command)


def test_es1427_exploit_registers_channel_then_impact_relays():
    """全链路（纯函数层）：ExploitRemoteService(csle-es1427) SUCCESS → target_channel 自动登记
    （登记端零改动）→ Impact 经 groovy 中继在目标执行 → SUCCESS。"""
    steps = [
        FakeStep(1, 'ExploitRemoteService', params={'exploit_id': 'csle-es1427'}),
        FakeStep(2, 'Impact', params={'service': 'elasticsearch'}),
    ]
    entries = {
        'ExploitRemoteService': {
            'command_template': 'exploit_probe {target_ip}',
            'success_judge': 'uid=',
        },
        'Impact': {'command_template': 'kill {service}', 'judge_hook': None, 'success_judge': ''},
    }
    ctx = {}
    runner = FakeRunner({'exploit_probe': (0, 'uid=101(systemd-coredump)')}, default=(0, 'done'))
    results = ae.execute_sequence(steps, lambda s: entries[s.action_name], ctx, runner)
    assert [r.actual for r in results] == [ae.SUCCESS, ae.SUCCESS]
    assert ctx.get('target_channel', {}).get('exploit_id') == 'csle-es1427'
    # Impact 经 Groovy 中继：calls 含中继 curl（/_search）与解码行（FakeRunner 语义等价记录）
    assert '  [decoded] kill elasticsearch' in runner.calls
    assert any(
        'POST http://10.0.1.20:9200/_search' in c
        for c in runner.calls
        if c != '  [decoded] kill elasticsearch'
    )
    # 注册表外的 exploit_id 不登记（如 sqli 无 shell，不得声称目标执行通道）
    ctx2 = {}
    steps2 = [FakeStep(1, 'ExploitRemoteService', params={'exploit_id': 'csle-sqli'})]
    entries2 = {'ExploitRemoteService': {'command_template': 'sqli', 'success_judge': 'FLAG{'}}
    r2 = ae.execute_sequence(
        steps2, lambda s: entries2[s.action_name], ctx2, FakeRunner({}, default=(0, 'FLAG{abc'))
    )
    assert r2[0].actual == ae.SUCCESS and 'target_channel' not in ctx2


def test_probe_port_resolution():
    """探活端口解析（2026-12-10）：显式 params.port 优先 → 通道默认端口 → 未知（不猜端口）。
    RELAY_CHANNELS 映射本体不动，默认端口放旁表 RELAY_PROBE_PORTS。"""
    es = {'exploit_id': 'csle-es1427'}
    assert ae.probe_port({}, es) == 9200
    assert ae.probe_port({'port': None}, es) == 9200  # Parameters.port 缺省 None → 回落默认
    assert ae.probe_port({'port': 443}, es) == 443
    assert ae.probe_port({'port': '8080'}, es) == 8080
    assert ae.probe_port({'port': 0}, es) is None
    assert ae.probe_port({'port': 70000}, es) is None
    assert ae.probe_port({'port': 'abc'}, es) is None
    assert ae.probe_port({}, {'exploit_id': 'csle-shellshock'}) == 80
    assert ae.probe_port({}, {'exploit_id': 'x-future'}) is None  # 无默认端口：不猜
    assert ae.probe_url({'target_ip': '10.0.0.1'}, es) == 'http://10.0.0.1:9200'
    assert ae.probe_url({'target_ip': ''}, es) is None  # 目标未知同样探不了
    assert ae.RELAY_CHANNELS == {'csle-shellshock': 'ua-echo', 'csle-es1427': 'groovy-exec'}


def test_http_code_parsing():
    assert ae.http_code('200') == '200'
    assert ae.http_code(' 000\n') == '000'
    assert ae.http_code('') == '' and ae.http_code(None) == ''  # 探活无效
    assert ae.http_code('curl: (7) Failed') == ''  # 非三位状态码不当作结果


def test_probe_status_real_path_shape():
    """生产链路形态（2026-12-10 实测）：curl 非零退出时 node_command 只回 stderr
    （-s 静默 → 空串），stdout 的 000 被 daemon 丢弃——服务真停时引擎看到的是 (7, '')。"""
    assert ae.probe_status(0, '200') == '200'
    assert ae.probe_status(7, '000') == '000'
    assert ae.probe_status(7, '') == '000'  # 服务真停
    assert ae.probe_status(28, '') == '000'  # 超时（如被 DROP）
    assert ae.probe_status(6, '') == ''  # 地址解析不了：探活无效
    assert ae.probe_status(0, '') == ''  # 没取到码且非连接层失败：探活无效
    assert ae.probe_status(0, 'curl: gone') == ''


def test_impact_vacuous_success_closed():
    """阴性对照（2026-12-10 实测口径）：生产上下文不带 port，旧逻辑空端口落到靶标 80
    （ES 在 9200，不通）→ `after_rc != 0` 即判 SUCCESS——杀一个不存在的进程也"成功"。
    现按通道默认端口探 9200：服务仍通 → 如实 FAIL；真停（连不上 000）→ SUCCESS。"""
    entry = {'command_template': 'kill {service}', 'judge_hook': 'impact_probe'}
    ctx = {'target_channel': {'exploit_id': 'csle-es1427', 'target_ip': '10.0.9.30'}}
    # ① 什么都没杀掉（服务仍应答 200）→ 必须 FAIL，且探活地址带 9200（不再是空端口）
    runner = FakeRunner({}, default=(0, '200'))
    r = ae.execute_step(
        FakeStep(2, 'Impact', target_ip='10.0.9.30', params={'service': '__no_such__'}),
        entry,
        ctx,
        runner,
    )
    assert r.actual == ae.FAIL and '探活仍通' in r.reason
    assert any(c.endswith('-m 5 http://10.0.9.30:9200') for c in runner.calls)
    # ② 真停 → 探活连不上 → SUCCESS
    r2 = ae.execute_step(
        FakeStep(2, 'Impact', target_ip='10.0.9.30', params={'service': 'elasticsearch'}),
        entry,
        ctx,
        FakeSeq([(0, 'killed'), (7, '000')]),
    )
    assert r2.actual == ae.SUCCESS and 'probe=http://10.0.9.30:9200' in r2.stdout_digest
    # ②' 生产链路形态：服务停时 node_command 只回 (7, '')（stdout 的 000 被丢弃）→ SUCCESS
    r2b = ae.execute_step(
        FakeStep(2, 'Impact', target_ip='10.0.9.30'),
        entry,
        ctx,
        FakeSeq([(0, 'killed'), (7, '')]),
    )
    assert r2b.actual == ae.SUCCESS and 'after= rc=7' in r2b.stdout_digest
    # ③ 仍返回 HTTP（非 000）一律算未停止——502/403 不再被误判为"已停"
    r3 = ae.execute_step(
        FakeStep(2, 'Impact', target_ip='10.0.9.30'),
        entry,
        ctx,
        FakeSeq([(0, 'killed'), (0, '503')]),
    )
    assert r3.actual == ae.FAIL and '探活仍通' in r3.reason
    # ④ shellshock 通道默认 80（既有演练行为不变）+ 显式 params.port 覆盖
    ctx80 = {'target_channel': {'exploit_id': 'csle-shellshock', 'target_ip': '10.0.7.21'}}
    r4 = ae.execute_step(
        FakeStep(2, 'Impact', target_ip='10.0.7.21'),
        entry,
        ctx80,
        FakeSeq([(0, 'killed'), (0, '200')]),
    )
    assert 'probe=http://10.0.7.21:80 ' in r4.stdout_digest
    r5 = ae.execute_step(
        FakeStep(2, 'Impact', target_ip='10.0.9.30', params={'port': 8080}),
        entry,
        ctx,
        FakeSeq([(0, 'killed'), (7, '000')]),
    )
    assert 'probe=http://10.0.9.30:8080 ' in r5.stdout_digest
    # ⑤ 端口未知（通道无默认且未显式给出）→ 不执行、如实 FAIL
    saved = dict(ae.RELAY_PROBE_PORTS)
    ae.RELAY_PROBE_PORTS.pop('csle-es1427')
    try:
        ran = []
        r6 = ae.execute_step(
            FakeStep(2, 'Impact', target_ip='10.0.9.30'),
            entry,
            ctx,
            lambda c, timeout=None: (ran.append(c), (0, '000'))[1],
        )
        assert r6.actual == ae.FAIL and '探活端口未知' in r6.reason and not ran
    finally:
        ae.RELAY_PROBE_PORTS.clear()
        ae.RELAY_PROBE_PORTS.update(saved)
    # ⑥ 探活输出无效 → FAIL，不凭空判成功
    r7 = ae.execute_step(
        FakeStep(2, 'Impact', target_ip='10.0.9.30'), entry, ctx, FakeSeq([(0, 'killed'), (0, '')])
    )
    assert r7.actual == ae.FAIL and '探活无效' in r7.reason


class FakeSeq:
    """按调用顺序回放受控响应的执行器桩（探活/动作交错时序敏感的用例用）。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, command, timeout=None):
        self.calls.append(command)
        return self.replies.pop(0)


def test_degrade_probe_honest_baseline():
    """Degrade 探活（2026-12-10）：端口随通道带入；基线不可达/非 200/探活无效时不执行、
    如实 FAIL（旧逻辑 `after_rc != 0` 让空端口探活恒判降质成功）；基线 200 → 动作后
    非 200（含 000）才算降质。"""
    entry = {'command_template': 'kill_loop {service}', 'judge_hook': 'degrade_probe'}
    ctx = {'target_channel': {'exploit_id': 'csle-es1427', 'target_ip': '10.0.9.30'}}
    step = FakeStep(
        5, 'DegradeServices', target_ip='10.0.9.30', params={'service': 'elasticsearch'}
    )
    # ① 基线不可达（旧逻辑空真 SUCCESS）→ 如实 FAIL，动作不执行
    ran = []
    r = ae.execute_step(step, entry, ctx, lambda c, timeout=None: (ran.append(c), (7, '000'))[1])
    assert r.actual == ae.FAIL and '探活基线不可达' in r.reason
    assert all('kill_loop' not in c for c in ran)
    # ② 基线非 200 → 无法按可用性对比判定，未执行
    seq = FakeSeq([(0, '403')])
    r2 = ae.execute_step(step, entry, ctx, seq)
    assert r2.actual == ae.FAIL and 'HTTP 403' in r2.reason and len(seq.calls) == 1
    # ③ 基线 200、动作后仍 200 → 未降质
    r3 = ae.execute_step(step, entry, ctx, FakeSeq([(0, '200'), (0, 'killed'), (0, '200')]))
    assert r3.actual == ae.FAIL and '探活对比未显示服务可用性下降' in r3.reason
    # ③' 基线即生产形态的不可达 (7, '') → 同样如实 FAIL、未执行
    seq_b = FakeSeq([(7, '')])
    r3b = ae.execute_step(step, entry, ctx, seq_b)
    assert r3b.actual == ae.FAIL and '探活基线不可达' in r3b.reason and len(seq_b.calls) == 1
    # ④ 基线 200、动作后连不上 → 降质成立，探活地址带 9200
    r4 = ae.execute_step(step, entry, ctx, FakeSeq([(0, '200'), (0, 'killed'), (7, '000')]))
    assert r4.actual == ae.SUCCESS
    assert 'probe=http://10.0.9.30:9200' in r4.stdout_digest
    # ④' 动作后的生产形态 (7, '')（stdout 的 000 被丢弃）→ 同样判降质成立
    r4b = ae.execute_step(step, entry, ctx, FakeSeq([(0, '200'), (0, 'killed'), (7, '')]))
    assert r4b.actual == ae.SUCCESS and 'after= rc=7' in r4b.stdout_digest


def test_production_shape_chain_uses_channel_port():
    """生产形态链路（2026-12-10）：上下文同 _bind（无 placeholders、无 port），条目与
    参数取真实字典与 pydantic 模型。Exploit(csle-es1427) 建通道 → DegradeServices 的
    探活必须打到 9200（修复前为空端口）。"""
    import validation_sequences as vs

    def step(seq, name, **params):
        node = lambda ip: types.SimpleNamespace(ip=ip, subnet='', hostname='h')  # noqa: E731
        return types.SimpleNamespace(
            seq=seq,
            action_name=name,
            params=vs.Parameters(**params),
            source_node=node('10.0.6.10'),
            target_node=node('10.0.6.30'),
        )

    calls = []
    replies = [(0, '200'), (7, '')]  # 基线通 → 动作后连不上（生产形态：只回退出码）

    def runner(cmd, timeout=None):
        calls.append(cmd)
        if 'http_code' in cmd:
            return replies.pop(0)
        return (0, 'uid=0(root) gid=0(root)')  # Exploit 判据；中继 kill 的输出不参与判定

    results = ae.execute_sequence(
        [
            step(1, 'ExploitRemoteService', exploit_id='csle-es1427'),
            step(2, 'DegradeServices', service='elasticsearch'),
        ],
        vs._engine_resolver(validation_actions.catalog(), None),
        {},
        runner,
    )
    assert [r.actual for r in results] == [ae.SUCCESS, ae.SUCCESS]
    probes = [c for c in calls if 'http_code' in c]
    assert probes and all(c.endswith('-m 5 http://10.0.6.30:9200') for c in probes)
    assert any('POST http://10.0.6.30:9200/_search' in c for c in calls)  # kill 经 Groovy 中继送达


def test_es1427_doc_template_renders_and_decodes():
    """文档对照层模板（2380c1b）：base64 可解码、可编译、占位符齐全。运行时用
    CSLE_MACHINE 的 heredoc 版（route_exploit 合并时覆盖），两层都要立得住。"""
    entry = validation_actions.CSLE_EXPLOIT_ENTRIES['ExploitCsleEs1427']
    assert entry['success_judge'] == 'uid=' and entry['exploit_id'] == 'csle-es1427'
    rendered, missing = ae.render(entry['command_template'], {'target_ip': '10.0.9.30'})
    assert not missing, missing
    m = re.search(r'echo ([A-Za-z0-9+/=]+) \| base64 -d', rendered)
    assert m, rendered[:120]
    code = base64.b64decode(m.group(1)).decode()
    compile(code, 'es1427_payload', 'exec')
    assert 'getRuntime' in code and '9200' in code


def test_timed_normal_exception_and_timeout_does_not_block_process_exit():
    """_timed 使用真 daemon 线程：正常回传、异常重抛、超时返回 124 且不阻塞 Python 进程退出。"""
    import os
    import subprocess
    import time

    import pytest

    assert ae._timed(lambda cmd: (0, f'ok:{cmd}'), 'echo hi', 5) == (0, 'ok:echo hi')
    with pytest.raises(RuntimeError, match='boom'):
        ae._timed(lambda cmd: (_ for _ in ()).throw(RuntimeError('boom')), 'x', 5)

    rc, out = ae._timed(lambda cmd: (time.sleep(0.5), (0, 'late'))[1], 'slow', 0.05)
    assert rc == 124 and 'timeout' in out

    # 子进程实证：底层命令阻塞 30s 超时后，进程必须立即退出而非卡死在 atexit
    pkg_dir = os.path.dirname(os.path.abspath(ae.__file__))
    probe = (
        f'import sys, time; sys.path.insert(0, {pkg_dir!r}); '
        'import action_executor as ae; '
        'rc, _ = ae._timed(lambda c: (time.sleep(30), (0, ""))[1], "hang", 0.05); '
        'assert rc == 124'
    )
    done = subprocess.run([sys.executable, '-c', probe], timeout=3, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_execute_sequence_callbacks_and_should_stop():
    """execute_sequence 支持 on_step_start / on_step_done / should_stop，不破坏默认调用。"""
    entries = {
        'DiscoverRemoteSystems': {'command_template': 'echo ok', 'success_judge': 'ok'},
        'ServiceDiscovery': {'command_template': 'echo ok', 'success_judge': 'ok'},
    }
    steps = [
        FakeStep(1, 'DiscoverRemoteSystems'),
        FakeStep(2, 'ServiceDiscovery'),
    ]
    events = []
    stop_flag = {'stop': False}

    def on_start(step):
        events.append(('start', step.seq))

    def on_done(result):
        events.append(('done', result.seq, result.actual))
        if result.seq == 1:
            stop_flag['stop'] = True

    results = ae.execute_sequence(
        steps,
        lambda s: entries[s.action_name],
        {},
        lambda cmd, timeout=None: (0, 'ok'),
        on_step_start=on_start,
        on_step_done=on_done,
        should_stop=lambda: stop_flag['stop'],
    )
    assert len(results) == 1 and results[0].seq == 1 and results[0].actual == ae.SUCCESS
    assert events == [('start', 1), ('done', 1, ae.SUCCESS)]
