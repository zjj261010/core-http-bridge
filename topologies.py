"""Persistent topology drafts, deployments, and authoritative template bindings."""

import copy
import threading
from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Query

import platform_db
import repository as repo
import versions

router = APIRouter()
mutation_lock = threading.RLock()

# 部署绑定随节点落库的字段白名单(定义节点 → bindings[str(nid)]);防火墙固化基线
# (firewall_rules,导出为基线 P2)与 firewall 标记同通道。
BINDING_NODE_FIELDS = (
    'instance',
    'instance_version',
    'target_name',
    'target_version',
    'image_ref',
    'service_overrides',
    'service_selection',
    'effective_services',
    'validation_source',
    'validation_http_port',
    'firewall',
    'firewall_rules',
)


def display_name(run):
    """Resolve presentation metadata without rewriting immutable execution snapshots."""
    if run.get('topology_name'):
        return run['topology_name']
    if not run.get('topology_id') and run.get('captured_topology_name'):
        return run['captured_topology_name']
    topology_id = run.get('topology_id') or run.get('captured_topology_id')
    if topology_id:
        number = (
            run.get('revision')
            if run.get('topology_id')
            else run.get('captured_topology_revision', 1)
        )
        revision = repo.read('topology_revisions', str(topology_id) + ':' + str(number))
        saved = revision or repo.read('topologies', topology_id)
        if saved and saved.get('name'):
            return saved['name']
    for key in ('source', 'execution_definition', 'snapshot'):
        if (run.get(key) or {}).get('name'):
            return run[key]['name']
    if run.get('definition_name'):
        return run['definition_name']
    return '会话 ' + str(run.get('core_sid', ''))


@router.get('/topology-workspace')
def workspace(summary: bool = False):
    """Join saved configurations and live execution identities without rewriting history."""
    from core.services.manager import ServiceManager

    import app
    import core_adapter

    saved = list(repo.read('topologies').values())
    sessions = []
    error = None
    try:
        summaries = app.bridge.get_sessions()
        tokens = core_adapter.identities(app.bridge) if summaries else {}
        with repo.connection() as connection:
            active = {
                row['core_sid']: dict(row)
                for row in connection.execute(
                    "SELECT core_sid,drill_id,identity FROM drills WHERE status='active'"
                )
            }
        for info in summaries:
            session = app._session_summary_to_dict(info)
            token = tokens.get(str(info.id))
            owner = active.get(info.id)
            session.update(
                identity=token,
                drill_id=owner['drill_id']
                if owner and token and owner['identity'] == token
                else None,
            )
            sessions.append(session)
    except Exception:
        # Saved definitions/history remain useful when CORE is unavailable.
        sessions = []
        error = '无法读取 CORE 实时状态；已保存的拓扑和历史记录仍可查看。'
    if summary:
        live_drills = [session['drill_id'] for session in sessions if session.get('drill_id')]
        # 活跃 drill 历史同样设窗口（2026-11-30 现场：拓扑列表历史记录无限增长）
        history = repo.deployment_rows(limit=50, drill_ids=live_drills, include_bindings=True)
        history.extend(repo.deployment_rows(limit=24, archived=True))
        history = list({run['deployment_id']: run for run in history}.values())
        history.sort(key=lambda run: (run.get('created_at') or '', run['deployment_id']))
    else:
        history = copy.deepcopy(list(repo.read('deployments').values()))
    by_sid = {s['id']: s for s in sessions}
    labels = {1: '未启动', 2: '配置中', 3: '启动中', 4: '运行中', 5: '停止中', 6: '已关闭'}
    for run in history:
        run['display_name'] = display_name(run)
        run['saved_topology_id'] = run.get('topology_id') or run.get('captured_topology_id')
        live = by_sid.get(run.get('core_sid'))
        run['live'] = bool(
            live
            and live.get('drill_id')
            and live['drill_id'] == run.get('drill_id')
            and run.get('status') not in ('superseded', 'failed', 'closed', 'interrupted')
        )
        run['current_state'] = live['state'] if run['live'] else None
        run['current_status'] = (
            labels.get(live['state'], '未知')
            if run['live']
            else ('状态待确认' if error else '历史记录')
        )
        if run['live'] and live['state'] == 1 and run.get('status') == 'stopped':
            run['current_status'] = '已停止'
    for session in sessions:
        run = next(
            (r for r in history if r['live'] and r.get('drill_id') == session.get('drill_id')), None
        )
        session['display_name'] = run['display_name'] if run else '会话 ' + str(session['id'])
    history_counts = {}
    with repo.connection() as connection:
        active_drill_ids = {
            row['drill_id']
            for row in connection.execute("SELECT drill_id FROM drills WHERE status='active'")
        }
        for row in connection.execute(
            "SELECT COALESCE(json_extract(body,'$.topology_id'),"
            "json_extract(body,'$.captured_topology_id')) AS tid,"
            "json_extract(body,'$.status') AS status,"
            "json_extract(body,'$.drill_id') AS drill_id "
            "FROM documents WHERE collection='deployments'"
        ):
            tid = row['tid']
            if not tid:
                continue
            if row['status'] in ('superseded', 'failed', 'closed', 'interrupted') or (
                row['drill_id'] not in active_drill_ids
            ):
                history_counts[tid] = history_counts.get(tid, 0) + 1
    return {
        'ok': True,
        'data': {
            'topologies': saved,
            'deployments': history,
            'sessions': sessions,
            'history_counts': history_counts,
            'runtime_error': error,
            'native_models': ServiceManager().defaults,
            'updated_at': repo.now(),
        },
    }


@router.get('/deployment-history')
def deployment_history(
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
    topology_id: str | None = None,
    drill_id: str | None = None,
    with_network: bool = False,
    archived: bool = False,
):
    runs = repo.deployment_rows(
        limit=limit + 1,
        offset=offset,
        topology_id=topology_id,
        drill_ids=[drill_id] if drill_id else None,
        with_network=with_network,
        archived=archived,
    )
    for run in runs:
        run['display_name'] = display_name(run)
        run['saved_topology_id'] = run.get('topology_id') or run.get('captured_topology_id')
    return {'ok': True, 'data': {'items': runs[:limit], 'has_more': len(runs) > limit}}


@router.get('/deployments/{deployment_id}')
def deployment_detail(deployment_id: str):
    record = repo.read('deployments', deployment_id)
    if not record:
        raise HTTPException(404, '运行记录不存在')
    return {'ok': True, 'data': record}


def _checked_session(sid, identity):
    import app
    import core_adapter

    if not identity or core_adapter.identities(app.bridge).get(str(sid)) != identity:
        raise HTTPException(409, '该会话已结束或被替换，请刷新拓扑列表。')
    return app.bridge.get_session(sid)


@router.get('/topology-workspace/sessions/{sid}')
def workspace_session(sid: int, identity: str):
    _checked_session(sid, identity)
    return {'ok': True, 'data': snapshot_session(sid)}


@router.post('/topology-workspace/sessions/{sid}/{action}')
def workspace_action(sid: int, action: str, body: dict):
    import app

    with mutation_lock:
        session = _checked_session(sid, body.get('identity'))
        if action == 'stop':
            if app._enum_val(session.state) != 4:
                raise HTTPException(409, '会话当前不在运行中，请刷新状态。')
            result = app.stop_session(sid)
        elif action == 'delete':
            result = app.delete_session(sid)
        elif action == 'connectivity':
            return connectivity(sid, body)
        elif action == 'capture':
            try:
                with repo.transaction():
                    record = save({'definition': body.get('definition') or snapshot_session(sid)})
                    run = for_session(sid)
                    run['captured_topology_id'] = record['topology_id']
                    run['captured_topology_name'] = record['name']
                    run['captured_topology_revision'] = record['revision']
                    repo.put('deployments', run['deployment_id'], run)
                return {'ok': True, 'data': _with_warnings(record)}
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        else:
            raise HTTPException(404, '未知拓扑操作')
        if not isinstance(result, dict) or not result.get('result'):
            raise HTTPException(502, 'CORE 未完成操作，请刷新状态后查看。')
        return {'ok': True, 'data': result}


def validate(definition, pin=True, *, check_local=False):
    import ipaddress

    import app
    import native_services
    import network_activity

    if definition.get('format') == 'core-xml':
        if definition.get('real_hosts'):
            raise ValueError('原生 XML 想定暂不支持配置外部真机（real_hosts）')
        import xml.etree.ElementTree as ET

        try:
            root = ET.fromstring(definition['xml_text'])
        except (ET.ParseError, KeyError, TypeError) as e:
            raise ValueError('原生 XML 内容无效: ' + str(e)) from e
        if root.tag != 'scenario':
            raise ValueError('原生 XML 根节点必须是 scenario')
        if check_local:
            import native_xml

            bindings = native_xml.read_bindings(root)
            images = set()
            for device in root.findall('./devices/device'):
                binding = bindings.get(device.get('id'), {})
                if not isinstance(binding, dict):
                    raise ValueError('XML 节点绑定必须是对象')
                resolved = {}
                if binding.get('instance'):
                    resolved, _ = versions.resolve(
                        binding['instance'],
                        binding.get('instance_version'),
                        binding.get('service_overrides'),
                        prepare_files=False,
                    )
                image = resolved.get('image') or device.get('image')
                if image:
                    images.add(image)
            require_local_images(images)
        return copy.deepcopy(definition)
    topo = app.TopologyInput.model_validate(definition)
    ids = [n.id for n in topo.nodes] + [w.id for w in topo.wlans]
    if len(ids) != len(set(ids)):
        raise ValueError('节点 ID 重复')
    kinds, images = {}, set()
    for node in topo.nodes:
        resolved = {}
        if node.type.lower() not in app._NODE_TYPE_MAP:
            raise ValueError('未知节点类型: ' + node.type)
        if node.instance:
            resolved, _ = versions.resolve(
                node.instance,
                node.instance_version,
                node.service_overrides,
                prepare_files=not check_local,
            )
            if node.image and node.image not in (resolved.get('image'), resolved.get('image_ref')):
                raise ValueError('节点镜像与模板版本不一致: ' + str(node.id))
            if node.services is not None:
                template = repo.revision('template', node.instance, resolved['instance_version'])
                canonical = {s['name'] for s in template.get('services', [])}
                if set(node.services) not in (set(resolved['services']), canonical):
                    raise ValueError('节点服务与模板版本不一致: ' + str(node.id))
            if pin:
                node.instance_version = resolved['instance_version']
        if getattr(node, 'external_service_files', None):
            raise ValueError(node.name + ' 包含 CORE GUI 文件模板，请使用原生 XML 保留该配置')
        node_type = resolved.get('type', node.type).lower()
        kinds[node.id] = node_type
        if node_type in native_services.NATIVE_TYPES:
            names = resolved.get('services', node.services) or []
            native_services.check_selection(names, node.service_configs)
        elif node.service_configs:
            raise ValueError('只有 CORE 原生节点支持单节点服务参数和文件覆盖')
        image = resolved.get('image') or node.image
        if image:
            images.add(image)
    for link in topo.links:
        if link.node1_id not in ids or link.node2_id not in ids or link.node1_id == link.node2_id:
            raise ValueError('链路端点不存在或相同')
        for key in ('iface1', 'iface2'):
            iface = getattr(link, key)
            if not iface:
                continue
            for family, maximum in (('ip4', 32), ('ip6', 128)):
                address = getattr(iface, family)
                mask = getattr(iface, family + '_mask')
                if mask is not None and not 0 <= mask <= maximum:
                    raise ValueError(f'{key} 的 {family} 掩码位须为 0–{maximum}')
                if address:
                    try:
                        parsed = ipaddress.ip_address(address)
                        if parsed.version != (4 if family == 'ip4' else 6):
                            raise ValueError()
                    except ValueError as exc:
                        raise ValueError(f'{key} 的 {family} 地址无效: {address}') from exc
            if iface.id is not None and iface.id < 0:
                raise ValueError('接口 ID 不能为负数')
            # CORE/protobuf returns 0 when MTU was not explicitly configured.
            if iface.mtu not in (None, 0) and not 68 <= iface.mtu <= 65535:
                raise ValueError('MTU 须为 68–65535，或留空使用自动值')
        if link.options:
            for key in ('bandwidth', 'delay', 'jitter', 'buffer', 'burst'):
                value = getattr(link.options, key)
                if value is not None and value < 0:
                    raise ValueError(f'链路参数 {key} 不能为负数')
            for key in ('loss', 'dup'):
                value = getattr(link.options, key)
                if value is not None and not 0 <= value <= 100:
                    raise ValueError(f'链路参数 {key} 须为 0–100')
    normalized = topo.model_dump(exclude_none=True)
    sources = [node for node in topo.nodes if node.validation_source]
    targets = [node for node in topo.nodes if node.validation_http_port]
    if len(sources) > 1 or len(targets) > 1:
        raise ValueError('每个拓扑至多标记一个序列执行节点和一个 HTTP 验证目标')
    if any(kinds[node.id] not in network_activity.LOCAL_NODE_TYPES for node in sources + targets):
        raise ValueError('序列验证节点须为本机 CORE 原生节点或 Docker 节点')
    if sources and targets and sources[0].id == targets[0].id:
        raise ValueError('序列执行节点和 HTTP 验证目标须为不同节点')
    if topo.network_activity and (topo.network_activity.traffic or topo.network_activity.probes):
        network_activity.validate(topo.network_activity, normalized, kinds)
    else:
        normalized.pop('network_activity', None)
    if check_local:
        require_local_images(images)
    # 真机接入段（docs/真机接入拓扑-开发方案.md）：独立于 CORE 节点，永不传 daemon——
    # 在归一化定义上校验（节点类型已是字符串），失败即拒存
    if normalized.get('real_hosts'):
        import realhost

        try:
            normalized['real_hosts'] = realhost.validate_hosts(normalized, realhost.current_pool())
        except realhost.RealhostError as error:
            raise ValueError(str(error)) from error
    else:
        normalized.pop('real_hosts', None)
    return normalized


def require_local_images(images):
    import shlex

    import target_admin

    missing = [
        image
        for image in sorted(images)
        if target_admin._docker('image inspect ' + shlex.quote(image), 30)[1]
    ]
    if missing:
        raise ValueError('本机缺少镜像，请先导入：' + '、'.join(missing))


@router.post('/topologies/import-check')
def import_check(body: dict):
    definition = body.get('definition')
    if not isinstance(definition, dict):
        raise HTTPException(400, '缺少拓扑定义')
    try:
        validate(definition, check_local=True)
    except (ValueError, OSError) as error:
        raise HTTPException(400, str(error)) from error
    data = {
        'same_name': any(
            record['name'] == definition.get('name') for record in repo.read('topologies').values()
        )
    }
    import realhost

    if warnings := realhost.access_warnings(definition):
        data['warnings'] = warnings
    return {'ok': True, 'data': data}


def save(body, topology_id=None):
    definition = validate(body.get('definition') or body)
    if definition.get('real_hosts'):
        import realhost

        try:
            # R9：同网段的两台真机须接在同一广播段（级联算同一段），否则真机会静默通到另一段
            realhost.validate_segments(definition)
        except realhost.RealhostError as error:
            raise ValueError(str(error)) from error
    topology_id = topology_id or repo.identifier('topo')
    existing = repo.read('topologies', topology_id)
    if existing and body.get('revision') != existing['revision']:
        raise HTTPException(409, '草稿已被其他操作修改，请重新打开')
    record = {
        'topology_id': topology_id,
        'revision': (existing or {}).get('revision', 0) + 1,
        'name': definition.get('name', 'topology'),
        'definition': definition,
        'updated_at': repo.now(),
    }
    with repo.transaction():
        repo.put('topology_revisions', topology_id + ':' + str(record['revision']), record)
        return repo.put('topologies', topology_id, record)


def _with_warnings(record: dict) -> dict:
    """保存类响应带上同网段提醒（非空才带）。

    ⚠ 必须在落库之后由端点拼接：save() 返回的就是 repo.put 存进去的那个字典，往里加
    warnings 会被持久化。只提醒不拦——撞别的想定只在"两个同时部署且都接真机"时才出问题，
    那是部署时拒；撞宿主网络是接管前预检拒。
    """
    import realhost

    if warnings := realhost.access_warnings(record.get('definition') or {}, record['topology_id']):
        return {**record, 'warnings': warnings}
    return record


@router.get('/topologies')
def listing():
    return {'ok': True, 'data': list(repo.read('topologies').values())}


@router.post('/topologies', status_code=201)
def create(body: dict):
    with mutation_lock:
        try:
            return {'ok': True, 'data': _with_warnings(save(body))}
        except ValueError as e:
            raise HTTPException(400, str(e))


@router.get('/topologies/{topology_id}')
def get(topology_id: str):
    d = repo.read('topologies', topology_id)
    if not d:
        raise HTTPException(404, '草稿不存在')
    return {'ok': True, 'data': d}


@router.put('/topologies/{topology_id}')
def update(topology_id: str, body: dict):
    with mutation_lock:
        try:
            return {'ok': True, 'data': _with_warnings(save(body, topology_id))}
        except ValueError as e:
            raise HTTPException(400, str(e))


def _topology_id_of(d):
    if not isinstance(d, dict):
        return None
    return d.get('topology_id') or d.get('captured_topology_id')


def _prune_deployments_locked(topology_id: str | None = None):
    """在已持 mutation_lock 下清理可删部署记录；未释放真机先回收，失败保留台账。"""
    removed = []
    kept_ids = []
    for d in list(repo.read('deployments').values()):
        if topology_id is not None and _topology_id_of(d) != topology_id:
            continue
        if not _deployment_removable(d):
            continue
        if _has_unreleased_realhost(d):
            updated, all_ok = _teardown_states(d['realhost_state'], d.get('core_sid'))
            d['realhost_state'] = updated
            if not all_ok:
                repo.put('deployments', d['deployment_id'], d)
                kept_ids.append(d['deployment_id'])
                continue
        repo.remove('deployments', d['deployment_id'])
        removed.append(d['deployment_id'])
    return removed, kept_ids


@router.delete('/topologies/{topology_id}')
def delete(
    topology_id: str,
    stop_sessions: bool = False,
    delete_history: bool = False,
):
    stopped_sessions = []
    if stop_sessions:
        import app
        import core_adapter

        live_candidates = []
        with mutation_lock:
            with repo.connection() as connection:
                active_drills = {
                    row['drill_id']: {
                        'core_sid': row['core_sid'],
                        'identity': row['identity'],
                    }
                    for row in connection.execute(
                        "SELECT drill_id, core_sid, identity FROM drills WHERE status='active'"
                    )
                }
            seen = set()
            for d in repo.read('deployments').values():
                if _topology_id_of(d) != topology_id:
                    continue
                if d.get('status') in ('superseded', 'failed', 'closed', 'interrupted'):
                    continue
                drill_id = d.get('drill_id')
                info = active_drills.get(drill_id)
                if info and drill_id not in seen:
                    seen.add(drill_id)
                    live_candidates.append((drill_id, info['core_sid'], info['identity']))
        if live_candidates:
            try:
                summaries = app.bridge.get_sessions()
                tokens = core_adapter.identities(app.bridge) if summaries else {}
            except Exception as exc:
                raise HTTPException(
                    502, '无法连接 CORE 停止关联会话，已保留拓扑配置，请稍后重试。'
                ) from exc
            stop_errors = []
            for drill_id, sid, identity in live_candidates:
                if identity and tokens.get(str(sid)) == identity:
                    try:
                        res = app.delete_session(sid)
                        if isinstance(res, dict) and res.get('result'):
                            stopped_sessions.append(sid)
                        else:
                            stop_errors.append(f'会话 {sid}')
                    except Exception:
                        stop_errors.append(f'会话 {sid}')
                else:
                    # 对应 CORE 会话已不存在或已换身份，关闭遗留活跃演练以免阻塞清理历史
                    with repo.connection() as connection:
                        connection.execute(
                            "UPDATE drills SET status='interrupted', closed_at=? "
                            "WHERE drill_id=? AND status='active'",
                            (platform_db._now(), drill_id),
                        )
                    platform_db.release_deploy_refs(drill_id=drill_id)
            if stop_errors:
                raise HTTPException(
                    502,
                    '关联会话停止失败（' + '、'.join(stop_errors) + '），已保留拓扑配置，请重试。',
                )
    with mutation_lock:
        existing = repo.read('topologies', topology_id)
        name = existing.get('name') if isinstance(existing, dict) else None
        repo.remove('topologies', topology_id)
        removed_history, kept_history = (
            _prune_deployments_locked(topology_id) if delete_history else ([], [])
        )
        platform_db.write_audit(
            'topology.delete',
            name=name or topology_id,
            topology_id=topology_id,
            stop_sessions=stop_sessions,
            delete_history=delete_history,
            stopped_sessions=stopped_sessions,
            removed_history=len(removed_history),
            kept_history=len(kept_history),
        )
    return {
        'ok': True,
        'data': {
            'topology_id': topology_id,
            'stopped_sessions': stopped_sessions,
            'removed_history': removed_history,
            'kept_history': kept_history,
        },
    }


def _deployment_removable(d) -> bool:
    """部署记录可删除/不具否决权：状态终态，或其演练已关闭/中断/不存在（2026-11-30 现场：
    历史会话把模板永久锁死且无任何删除手段——终态审计记录不再拥有否决权，并提供删除端点）"""
    if not isinstance(d, dict):
        return True
    if d.get('status') in ('superseded', 'failed', 'closed', 'interrupted'):
        return True
    return platform_db.drill_status(d.get('drill_id')) in (None, 'closed', 'interrupted')


def _has_unreleased_realhost(d) -> bool:
    if not isinstance(d, dict):
        return False
    return any('veth_host' in s and not s.get('released') for s in (d.get('realhost_state') or []))


def _teardown_states(states, sid):
    """回收部署中的真机宿主资源，按逐项回收结果更新 released 标记；返回 (updated_states, all_released)。"""
    if not states:
        return states, True
    if not any('veth_host' in s and not s.get('released') for s in states):
        return [dict(s, ok=False, released=True) for s in states], True
    try:
        import realhost

        results = realhost.teardown(states, sid)
    except Exception as error:
        __import__('app').logger.warning('realhost teardown failed for session %s: %s', sid, error)
        updated = [
            dict(s, ok=False, released=False, teardown_error=str(error)[:200])
            if 'veth_host' in s and not s.get('released')
            else dict(s, ok=False, released=True)
            for s in states
        ]
        return updated, False
    by_name = {r.get('name'): r for r in (results or []) if isinstance(r, dict)}
    updated = []
    all_ok = True
    for s in states:
        if 'veth_host' not in s or s.get('released'):
            updated.append(dict(s, ok=False, released=True))
            continue
        res = by_name.get(s.get('name'))
        if res is not None and res.get('ok') is False:
            all_ok = False
            err_msg = '；'.join(res.get('errors') or []) or '宿主资源回收未完成'
            updated.append(dict(s, ok=False, released=False, teardown_error=err_msg[:300]))
        else:
            entry = dict(s, ok=False, released=True)
            entry.pop('teardown_error', None)
            updated.append(entry)
    return updated, all_ok


@router.delete('/deployments/{deployment_id}')
def delete_deployment(deployment_id: str):
    with mutation_lock:
        d = repo.read('deployments', deployment_id)
        if not d:
            raise HTTPException(404, '部署记录不存在')
        if not _deployment_removable(d):
            raise HTTPException(409, '部署仍活跃（演练未关闭），不能删除历史记录')
        if _has_unreleased_realhost(d):
            updated, all_ok = _teardown_states(d['realhost_state'], d.get('core_sid'))
            d['realhost_state'] = updated
            if not all_ok:
                repo.put('deployments', deployment_id, d)
                raise HTTPException(
                    409, '该部署的真机宿主资源尚未回收成功，暂不能删除历史记录（请先清理宿主资源）'
                )
        repo.remove('deployments', deployment_id)
        platform_db.write_audit('deployment.history.delete', deployment_id=deployment_id)
        return {'ok': True, 'data': {'removed': deployment_id}}


@router.post('/deployments/prune')
def prune_deployments(body: dict | None = Body(default=None)):
    """一键清理可删的部署历史（终态/演练已关闭）；可选按 topology_id 局部清理。"""
    topology_id = (body or {}).get('topology_id') or None
    with mutation_lock:
        removed, kept_ids = _prune_deployments_locked(topology_id)
        platform_db.write_audit(
            'deployment.history.prune',
            count=len(removed),
            **({'topology_id': topology_id} if topology_id else {}),
            **({'kept': len(kept_ids)} if kept_ids else {}),
        )
        return {
            'ok': True,
            'data': {
                'removed': removed,
                'kept': len(repo.read('deployments')),
                'kept_ids': kept_ids,
            },
        }


def for_session(sid):
    drill = platform_db.ensure_drill(sid)
    for d in repo.read('deployments').values():
        if d.get('drill_id') == drill and d.get('status') in ('defined', 'running', 'stopped'):
            return d
    d = {
        'deployment_id': repo.identifier('deploy'),
        'core_sid': sid,
        'drill_id': drill,
        'status': 'defined',
        'created_at': repo.now(),
        'bindings': {},
        'snapshot': None,
    }
    return repo.put('deployments', d['deployment_id'], d)


def bindings(sid):
    drill = platform_db.get_active_drill(sid)
    workspace = repo.read('session_workspaces', str(sid))
    if workspace and workspace.get('drill_id') == drill:
        return workspace['bindings']
    return next(
        (
            d.get('bindings', {})
            for d in repo.read('deployments').values()
            if d.get('drill_id') == drill
        ),
        {},
    )


def _workspace(sid):
    current = for_session(sid)
    existing = repo.read('session_workspaces', str(sid))
    if existing and existing.get('drill_id') == current['drill_id']:
        return existing
    return {
        'core_sid': sid,
        'drill_id': current['drill_id'],
        'deployment_id': current['deployment_id'],
        'bindings': copy.deepcopy(current.get('bindings', {})),
    }


def bind(sid, nid, data):
    with repo.transaction():
        workspace = _workspace(sid)
        workspace['bindings'][str(nid)] = data
        repo.put('session_workspaces', str(sid), workspace)


def unbind(sid, nid):
    with repo.transaction():
        workspace = _workspace(sid)
        workspace['bindings'].pop(str(nid), None)
        repo.put('session_workspaces', str(sid), workspace)


def set_node_binding_field(sid, nid, patch):
    """部署绑定的运行态字段写入(防火墙固化基线 firewall_rules):部署记录 + workspace 双写。

    bindings(sid) 优先读 session_workspaces,prepare_start 的 supersede 分支会把 workspace
    的绑定覆回部署记录——只写部署记录会在改定义重启后丢字段,双写保证两条路径一致。
    返回 deployment_id;无部署记录(裸会话)返回 None。
    """
    with mutation_lock, repo.transaction():
        record = for_session(sid)
        deployment_id = record.get('deployment_id')
        if not deployment_id:
            return None
        deployment = repo.read('deployments', deployment_id) or {}
        # setdefault 取真实 dict(空 bindings 是 falsy,`x or {}` 会落到临时 dict 上写入被丢)
        binding = deployment.setdefault('bindings', {}).setdefault(str(nid), {})
        binding.update(copy.deepcopy(patch))
        repo.put('deployments', deployment_id, deployment)
        workspace = repo.read('session_workspaces', str(sid))
        if workspace and workspace.get('drill_id') == record.get('drill_id'):
            wbinding = workspace.setdefault('bindings', {}).setdefault(str(nid), {})
            wbinding.update(copy.deepcopy(patch))
            repo.put('session_workspaces', str(sid), workspace)
        return deployment_id


def snapshot_session(sid):
    import app

    session = app.bridge.get_session(sid)
    bound = bindings(sid)
    nodes = []
    for n in session.nodes.values():
        b = bound.get(str(n.id), {})
        raw = app._node_to_dict(n)
        raw.update({key: value for key, value in b.items() if key != 'native_service_resets'})
        if b.get('native_service_resets'):
            raw.setdefault('service_configs', {}).update(
                {
                    name: None
                    for name in b['native_service_resets']
                    if name not in raw.get('service_configs', {})
                }
            )
        raw.update(
            type=next(
                (k for k, v in app._NODE_TYPE_MAP.items() if v == app._enum_val(n.type)), 'default'
            ),
            x=n.position.x,
            y=n.position.y,
        )
        raw['name'] = b.get('display_name') or n.name
        nodes.append(raw)
    links = [app._link_to_dict(l) for l in session.links or []]
    drill = platform_db.get_active_drill(sid)
    run = (
        next(
            (
                r
                for r in repo.read('deployments').values()
                if r.get('drill_id') == drill
                and r.get('status') in ('defined', 'running', 'stopped')
            ),
            None,
        )
        if drill
        else None
    )
    name = display_name(run) if run else f'session-{sid}'
    result = {
        'schema_version': 2,
        'name': name,
        'nodes': nodes,
        'links': links,
        'options': {
            k: getattr(v, 'value', str(v))
            for k, v in (getattr(session, 'options', {}) or {}).items()
        },
    }
    plan = (run.get('source') or {}).get('network_activity') if run else None
    if plan:
        result['network_activity'] = copy.deepcopy(plan)
    # 真机段同 network_activity 先例：CORE 里没有真机，RUNTIME 回读从部署 source 合并
    hosts = (run.get('source') or {}).get('real_hosts') if run else None
    if hosts:
        result['real_hosts'] = copy.deepcopy(hosts)
        import realhost

        live = {s.get('name'): s for s in (run.get('realhost_state') or [])}
        for host in result['real_hosts']:
            state = live.get(host.get('name')) or {}
            host['takeover'] = {
                k: state.get(k)
                for k in (
                    'ok',
                    'step',
                    'error',
                    'warnings',
                    'released',
                    'taking_over',
                    'teardown_error',
                )
                if k in state
            }
    return result


def state(sid, status):
    with mutation_lock:
        drill = platform_db.get_active_drill(sid)
        targets = [d for d in repo.read('deployments').values() if d.get('drill_id') == drill]
        if not targets:
            return
        # 宿主回收（可能涉及 systemctl stop）在 SQLite 写事务外执行，按逐项结果决定是否标记 released
        teardown_updates = {}
        if status in ('closed', 'stopped', 'superseded', 'interrupted'):
            for d in targets:
                if d.get('realhost_state'):
                    updated, _ = _teardown_states(d['realhost_state'], sid)
                    teardown_updates[d['deployment_id']] = updated
        with repo.transaction():
            for orig in targets:
                d = repo.read('deployments', orig['deployment_id'])
                if not d:
                    continue
                if orig['deployment_id'] in teardown_updates:
                    d['realhost_state'] = teardown_updates[orig['deployment_id']]
                d['status'] = status
                if status == 'running':
                    d['validation_epoch'] = repo.identifier('run')
                    d.pop('network_activity_start', None)
                if status == 'running' and not d.get('has_run'):
                    execution = snapshot_session(sid)
                    d.update(
                        has_run=True,
                        source=execution,
                        snapshot=execution,
                        execution_definition=execution,
                        bindings=copy.deepcopy(bindings(sid)),
                    )
                    if d.get('native_xml'):
                        d['native_xml'] = __import__('native_xml').export(
                            __import__('app').bridge, sid
                        )
                repo.put('deployments', d['deployment_id'], d)


def _signature(definition):
    import delivery_state

    nodes = []
    for node in definition.get('nodes', []):
        nodes.append(
            {
                k: node.get(k)
                for k in (
                    'id',
                    'name',
                    'type',
                    'model',
                    'image',
                    'instance',
                    'instance_version',
                    'target_name',
                    'target_version',
                    'service_overrides',
                    'service_selection',
                    'effective_services',
                    'service_configs',
                    'external_service_files',
                )
            }
        )
        nodes[-1]['services'] = sorted(node.get('services') or [])
        for role in ('validation_source', 'validation_http_port'):
            if node.get(role):
                nodes[-1][role] = node[role]
    links = copy.deepcopy(definition.get('links') or [])
    for link in links:
        for key in ('iface1', 'iface2'):
            if link.get(key):
                link[key].pop('name', None)
    # 真机段只纳入定义态字段，剥离 snapshot_session 注入的运行态 takeover 与画布坐标 x/y，
    # 避免带真机想定 stop→start 未改定义也被误判变化而强行 superseded / 签发新 drill_id
    real_hosts = [
        {
            k: h.get(k)
            for k in (
                'id',
                'name',
                'mode',
                'address',
                'attach_node',
                'credential',
                'ssh_user',
                'forward_subnet',
            )
        }
        for h in (definition.get('real_hosts') or [])
        if isinstance(h, dict)
    ]
    return delivery_state.digest(
        {
            'nodes': sorted(nodes, key=lambda n: n['id']),
            'links': sorted(links, key=lambda l: (l['node1_id'], l['node2_id'])),
            'options': definition.get('options') or {},
            'network_activity': definition.get('network_activity') or {},
            'real_hosts': sorted(real_hosts, key=lambda h: str(h.get('id'))),
        }
    )


def prepare_start(sid):
    """Freeze first execution; changed definitions become a new logical deployment."""
    import native_xml
    import platform_db

    with mutation_lock:
        current = for_session(sid)
        # Older deployments predate has_run; preserve their recorded execution.
        current.setdefault('has_run', current.get('status') in ('running', 'stopped'))
        definition = snapshot_session(sid)
        bound = copy.deepcopy(bindings(sid))
        native = (
            native_xml.export(__import__('app').bridge, sid) if current.get('native_xml') else None
        )
        changed = current.get('has_run', False) and _signature(
            current.get('execution_definition') or current.get('snapshot') or {}
        ) != _signature(definition)
        if current.get('has_run') and not changed:
            return current
        superseded_states = None
        if changed and _has_unreleased_realhost(current):
            superseded_states, _ = _teardown_states(current['realhost_state'], sid)
        with repo.transaction() as c:
            if changed:
                row = c.execute(
                    'SELECT identity FROM drills WHERE drill_id=?', (current['drill_id'],)
                ).fetchone()
                old = current
                if superseded_states is not None:
                    old['realhost_state'] = superseded_states
                old['status'] = 'superseded'
                repo.put('deployments', old['deployment_id'], old)
                platform_db.unsubscribe_events(sid)
                platform_db.close_drill(sid, 'superseded')
                platform_db.release_deploy_refs(core_sid=sid)
                drill = platform_db.issue_drill(sid, identity=row['identity'])
                current = {
                    'deployment_id': repo.identifier('deploy'),
                    'parent_deployment_id': old['deployment_id'],
                    'core_sid': sid,
                    'drill_id': drill,
                    'status': 'defined',
                    'created_at': repo.now(),
                    'bindings': bound,
                    'has_run': False,
                    'topology_name': display_name(old),
                }
                current.update(
                    {
                        key: old[key]
                        for key in (
                            'topology_id',
                            'revision',
                            'captured_topology_id',
                            'captured_topology_name',
                            'captured_topology_revision',
                        )
                        if key in old
                    }
                )
                for node in definition['nodes']:
                    if node['type'] == 'docker':
                        runtime = f'chb-{current["deployment_id"][-12:]}-{node["id"]}'
                        bound.setdefault(str(node['id']), {})['runtime_name'] = runtime
                        node['runtime_name'] = runtime
            current.update(
                source=definition,
                snapshot=definition,
                execution_definition=definition,
                bindings=bound,
            )
            if native:
                current['native_xml'] = native
            repo.put('deployments', current['deployment_id'], current)
            repo.put(
                'session_workspaces',
                str(sid),
                {
                    'core_sid': sid,
                    'drill_id': current['drill_id'],
                    'deployment_id': current['deployment_id'],
                    'bindings': bound,
                },
            )
            for nid, binding in bound.items():
                if binding.get('instance'):
                    platform_db.register_deploy_ref(
                        current['drill_id'],
                        sid,
                        int(nid),
                        binding['instance'],
                        binding['instance_version'],
                    )
        if changed:
            platform_db.subscribe_events(sid)
        return current


@router.get('/api/sessions/{sid}/topology')
def export(sid: int):
    return snapshot_session(sid)


@router.post('/api/sessions/{sid}/draft', status_code=201)
def capture(sid: int):
    return {'ok': True, 'data': _with_warnings(save(snapshot_session(sid)))}


def deploy_definition(definition, topology_id=None, revision=None, start=False):
    import app
    import native_services
    from core_adapter import activate

    normalized = validate(definition)
    if normalized.get('real_hosts'):
        import realhost

        try:
            # R9：同一想定里两台真机的接入网段重叠时须接在同一广播段（想定本身不成立 → 400）
            realhost.validate_segments(normalized)
        except realhost.RealhostError as error:
            raise HTTPException(400, str(error)) from error
        try:
            # 接入网段撞上别的活跃真机部署：建会话之前就拒（宿主网关地址与直连路由必须唯一）
            realhost.check_deploy_conflicts(normalized)
        except realhost.RealhostError as error:
            raise HTTPException(409, str(error)) from error
    if normalized.get('format') == 'core-xml':
        import native_xml

        response = native_xml.load(app.bridge, normalized['xml_text'], start)
        if not response['result']:
            raise ValueError('原生 XML 草稿部署失败')
        record = repo.read('deployments', response['deployment_id'])
        record.update(
            topology_id=topology_id, revision=revision, topology_name=normalized.get('name', '拓扑')
        )
        repo.put('deployments', record['deployment_id'], record)
        return record
    resolved = copy.deepcopy(normalized)
    deployment_id = repo.identifier('deploy')
    directories = set()
    required = set()
    bound = {}
    registered = None
    for node in resolved['nodes']:
        display = node['name']
        overrides = node.pop('service_configs', None)
        inherited = None
        if node.get('instance'):
            fields, dirs = versions.resolve(
                node['instance'], node.get('instance_version'), node.get('service_overrides')
            )
            inherited = fields.pop('service_configs', None)
            node.update(fields)
            directories.update(dirs)
        if node['type'] == 'docker':
            node['name'] = f'chb-{deployment_id[-12:]}-{node["id"]}'
        elif node['type'].lower() in ('default', 'router', 'host', 'pc'):
            # vnoded builds Unix socket/command paths from this value. Keep the user label in bindings.
            node['name'] = f'n{node["id"]}'
            names = node.get('services') or []
            configs = native_services.effective_configs(inherited, overrides, names)
            if configs:
                node['service_configs'] = configs
            if names:
                if registered is None:
                    registered = native_services.catalog(app.bridge)
                try:
                    native_services.check_selection(
                        names, configs, registered=registered, check_dependencies=True
                    )
                except ValueError as error:
                    raise ValueError(display + '：' + str(error)) from error
        bound[str(node['id'])] = {k: node[k] for k in BINDING_NODE_FIELDS if k in node}
        resets = [name for name, value in (overrides or {}).items() if value is None]
        if node.get('instance') and resets:
            bound[str(node['id'])]['native_service_resets'] = resets
        bound[str(node['id'])].update(display_name=display, runtime_name=node['name'])
        required.update(node.get('services') or [])
    require_local_images({node['image'] for node in resolved['nodes'] if node.get('image')})
    if directories:
        activation = activate(app.bridge, sorted(directories), sorted(required))
        if activation['missing']:
            raise ValueError('daemon 服务未注册: ' + ', '.join(activation['missing']))
    session = app.bridge.create_session()
    drill = platform_db.ensure_drill(session.id)
    platform_db.subscribe_events(session.id)
    record = {
        'deployment_id': deployment_id,
        'topology_id': topology_id,
        'revision': revision,
        'topology_name': normalized.get('name', '拓扑'),
        'snapshot': resolved,
        'source': normalized,
        'bindings': bound,
        'drill_id': drill,
        'core_sid': session.id,
        'status': 'defined',
        'created_at': repo.now(),
    }
    repo.put('deployments', deployment_id, record)
    try:
        app._build_topology(session.id, app.TopologyInput.model_validate(resolved))
        if start:
            result = app.start_session(session.id, app.StartSessionRequest())
            if not result.get('result'):
                record['diagnostics'] = [str(item) for item in result.get('exceptions') or []]
                if any('name too long' in item for item in record['diagnostics']):
                    raise ValueError('原生节点启动失败：CORE 运行目录过长，请缩短运行目录。')
                raise ValueError('节点启动失败，请展开本次运行记录中的启动诊断。')
        return repo.read('deployments', deployment_id)
    except Exception as exc:
        try:
            if app.bridge.delete_session(session.id):
                platform_db.close_drill(session.id, 'interrupted')
                platform_db.release_deploy_refs(core_sid=session.id)
                platform_db.unsubscribe_events(session.id)
        finally:
            record.update(status='failed', error=str(exc))
            repo.put('deployments', deployment_id, record)
        raise


@router.post('/topologies/{topology_id}/deploy', status_code=201)
def deploy(topology_id: str, body: dict):
    record = get(topology_id)['data']
    if body.get('revision') != record['revision']:
        raise HTTPException(409, '请重新打开并确认当前草稿版本')
    try:
        with mutation_lock:
            return {
                'ok': True,
                'data': deploy_definition(
                    record['definition'], topology_id, record['revision'], body.get('start', False)
                ),
            }
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get('/deployments')
def deployments():
    return {'ok': True, 'data': list(repo.read('deployments').values())}


@router.post('/deployments/{deployment_id}/redeploy', status_code=201)
def redeploy(deployment_id: str):
    with mutation_lock:
        d = repo.read('deployments', deployment_id)
        if not d:
            raise HTTPException(404, '部署不存在')
        if d.get('native_xml'):
            import app
            import native_xml

            response = native_xml.load(app.bridge, d['native_xml'])
            if not response['result']:
                raise HTTPException(400, 'XML 快照重新部署失败')
            return {'ok': True, 'data': repo.read('deployments', response['deployment_id'])}
        return {
            'ok': True,
            'data': deploy_definition(
                d.get('source') or d['snapshot'], d.get('topology_id'), d.get('revision')
            ),
        }


@router.post('/deployments/{deployment_id}/draft', status_code=201)
def draft_from_deployment(deployment_id: str):
    with mutation_lock:
        original = repo.read('deployments', deployment_id)
        if not original:
            raise HTTPException(404, '部署不存在')
        if original.get('native_xml'):
            definition = {
                'schema_version': 2,
                'format': 'core-xml',
                'name': 'history-' + deployment_id,
                'xml_text': original['native_xml'],
            }
        else:
            definition = copy.deepcopy(original.get('source') or original.get('snapshot'))
        if not definition:
            raise HTTPException(409, '该旧部署没有可恢复的定义，需从原始文件补录')
        return {'ok': True, 'data': _with_warnings(save(definition))}


@router.post('/topologies/{topology_id}/upgrade')
def upgrade(topology_id: str, body: dict):
    with mutation_lock:
        d = get(topology_id)['data']
        if body.get('revision') != d['revision']:
            raise HTTPException(409, '草稿版本已变化')
        if d['definition'].get('format') == 'core-xml':
            raise HTTPException(400, '原生 XML 请通过文件重新导入；原始扩展配置将完整保留')
        changes = []
        for n in d['definition']['nodes']:
            if n.get('instance') and (not body.get('node_ids') or n['id'] in body['node_ids']):
                latest = repo.revision('template', n['instance'])
                if latest and latest['version'] != n.get('instance_version'):
                    changes.append(
                        {
                            'node_id': n['id'],
                            'from': n.get('instance_version'),
                            'to': latest['version'],
                            'before': repo.revision(
                                'template', n['instance'], n.get('instance_version')
                            ),
                            'after': latest,
                        }
                    )
                    n['instance_version'] = latest['version']
                    for field in (
                        'services',
                        'model',
                        'type',
                        'image',
                        'image_ref',
                        'target_name',
                        'target_version',
                        'runtime_name',
                        'display_name',
                    ):
                        n.pop(field, None)
        if not body.get('confirm'):
            return {'ok': True, 'data': {'changes': changes}}
        return {
            'ok': True,
            'data': _with_warnings(
                save({'definition': d['definition'], 'revision': d['revision']}, topology_id)
            ),
        }


@router.post('/api/sessions/{sid}/connectivity')
def connectivity(sid: int, body: dict):
    """User-triggered IPv4 reachability, distinct from declaration/service readiness."""
    import ipaddress

    import app

    session = app.bridge.get_session(sid)
    if app._enum_val(session.state) not in (4, 5):
        raise HTTPException(409, '请先启动会话')
    probes = body.get('probes') or []
    if not probes:
        addresses = {}
        for n in session.nodes.values():
            if app._enum_val(n.type) not in (0, 15, 18):
                continue
            _, ifaces, _ = app.bridge.get_node(sid, n.id)
            addresses[n.id] = [f.ip4 for f in ifaces if f.ip4]
        probes = [
            {'source': source, 'target': ips[0]}
            for source in addresses
            for target, ips in addresses.items()
            if source != target and ips
        ][:30]
    if len(probes) > 30:
        raise HTTPException(400, '每次最多检查 30 项')
    results = []
    for p in probes:
        try:
            source = int(p['source'])
            target = str(ipaddress.IPv4Address(p['target']))
            if source not in session.nodes:
                raise ValueError('源节点不存在')
        except (ValueError, KeyError) as e:
            raise HTTPException(400, str(e))
        rc, out = app.bridge.node_command(sid, source, f'ping -n -c 1 -W 2 {target}', True, True)
        transport = 'node'
        if rc == 127 and app._enum_val(session.nodes[source].type) == 15:
            # Minimal images may omit ping; use the host binary in the same network namespace.
            import shlex
            import subprocess

            import target_admin

            runtime = session.nodes[source].name
            pid, code = target_admin._docker(
                'inspect --format {{.State.Pid}} ' + shlex.quote(runtime), 10
            )
            if code == 0 and pid.strip().isdigit() and int(pid) > 0:
                probe = subprocess.run(
                    [
                        'nsenter',
                        '-t',
                        pid.strip(),
                        '-n',
                        '--',
                        'ping',
                        '-n',
                        '-c',
                        '1',
                        '-W',
                        '2',
                        target,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                rc, out = probe.returncode, probe.stdout + probe.stderr
                transport = 'host-binary-in-node-netns'
        result = (
            'reachable'
            if rc == 0
            else 'unsupported'
            if rc == 127 or 'Operation not permitted' in out
            else 'unreachable'
        )
        results.append(
            {
                'source': source,
                'target': target,
                'result': result,
                'transport': transport,
                'detail': out[-1000:],
            }
        )
    return {
        'ok': True,
        'data': {
            'results': results,
            'complete': all(r['result'] != 'unsupported' for r in results),
            'all_reachable': bool(results) and all(r['result'] == 'reachable' for r in results),
        },
    }


@router.post('/api/sessions/{sid}/nodes/{nid}/replace-instance')
def replace_instance(sid: int, nid: int, body: dict):
    import app

    with mutation_lock:
        session = app.bridge.get_session(sid)
        if app._enum_val(session.state) != 1:
            raise HTTPException(409, '只能在定义态替换节点模板；请先停止会话')
        old, _, links = app.bridge.get_node(sid, nid)
        if app._enum_val(old.type) not in (0, 15, 18):
            raise HTTPException(400, '网络构件不能直接替换为终端节点')
        try:
            resolved, dirs = versions.resolve(body['instance'], body.get('instance_version'))
            if dirs:
                from core_adapter import activate

                result = activate(app.bridge, dirs, resolved['services'])
                if result['missing']:
                    raise ValueError('服务尚未注册: ' + str(result['missing']))
        except (ValueError, KeyError) as e:
            raise HTTPException(400, str(e))
        old_binding = bindings(sid).get(str(nid), {})
        removed = []
        created = False
        try:
            for link in links:
                if not app.bridge.delete_link(sid, link):
                    raise RuntimeError('删除原链路失败')
                removed.append(link)
            if not app.bridge.delete_node(sid, nid):
                raise RuntimeError('删除原节点失败')
            created = True
            node = app.NodeModel(
                id=nid,
                name=old_binding.get('display_name') or old.name,
                position=app.PositionModel(x=old.position.x, y=old.position.y),
                icon=old.icon,
                instance=body['instance'],
                instance_version=resolved['instance_version'],
            )
            app.add_node(sid, node)
            for link in links:
                app.bridge.add_link(sid, link)
            platform_db.release_deploy_ref_node(sid, nid)
            platform_db.register_deploy_ref(
                platform_db.ensure_drill(sid),
                sid,
                nid,
                body['instance'],
                resolved['instance_version'],
            )
            return {
                'ok': True,
                'data': {
                    'node_id': nid,
                    'instance': body['instance'],
                    'instance_version': resolved['instance_version'],
                },
            }
        except Exception as error:
            try:
                if created:
                    for link in links:
                        try:
                            app.bridge.delete_link(sid, link)
                        except Exception:
                            pass
                    app.bridge.delete_node(sid, nid)
                    app.bridge.add_node(sid, old)
                    if old_binding:
                        bind(sid, nid, old_binding)
                    platform_db.release_deploy_ref_node(sid, nid)
                    if old_binding.get('instance'):
                        platform_db.register_deploy_ref(
                            platform_db.ensure_drill(sid),
                            sid,
                            nid,
                            old_binding['instance'],
                            old_binding['instance_version'],
                        )
                for link in removed:
                    app.bridge.add_link(sid, link)
            except Exception as rollback:
                raise HTTPException(
                    500, f'替换失败: {error}；恢复失败: {rollback}，请保留部署快照排查'
                )
            raise HTTPException(400, f'替换失败，已恢复原节点和链路: {error}')
