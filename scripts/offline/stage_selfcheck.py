"""包内自检（verify_final.sh 在解包副本的 src 目录下运行，不产生 pyc）：import 级 + OpenAPI 路由数 + 关键端点与函数。

openapi 路径数来自级联说明 @openapi（环境变量 OPENAPI_N）；下面的函数锚点是逐轮累积的"包里必须有"清单——
新增功能时在这里补一行 hasattr 断言，老锚点不删（老功能被误删时这里会先炸）。
"""

import os

import app  # noqa: E402

paths = app.app.openapi()['paths']
print('openapi paths:', len(paths))
assert len(paths) == int(os.environ['OPENAPI_N']), (len(paths), os.environ.get('OPENAPI_N'))
for p in (
    '/realhosts/settings',  # 隧道地址池（GET/PUT 同路径）
    '/targets/categories',
    '/targets/categories/{category_id}',
    '/targets/image/category',
):
    assert p in paths, '缺路由 ' + p

import docker_exec  # noqa: E402

# 交互式 shell 统一 UTF-8 locale（12-15：靶标镜像无 LANG 时 readline 吞中文）
assert (
    'LC_ALL=C.UTF-8' in docker_exec.INTERACTIVE_SHELL
    and 'LANG=C.UTF-8' in docker_exec.INTERACTIVE_SHELL
)

import realhost as rh  # noqa: E402

for name in (
    'current_pool',
    'validate_pool',
    'used_indexes',
    'next_index',
    'check_deploy_conflicts',
    'pool_report',
    'preflight',
    'host_route_conflict',
    'probe_remote',
    'remote_conflicts',
    'tunnel_failure',
    '_release_chain',
    '_legacy_rule_spec',
    'restore',
    'deployment_realhosts',
    # 第五/六轮（12-11/14）
    'active_deployments',
    'access_subnets',
    'access_reservations',
    'access_warnings',
    'validate_segments',
    '_host_networks',
    '_host_network_conflicts',
    '_takeover_locked',
):
    assert hasattr(rh, name), 'realhost 缺 ' + name
assert rh.DEFAULT_TUNNEL_BASE == '10.250.0.0/16'
assert rh.validate_pool('10.251.0.0/16') == '10.251.0.0/16'
# 宿主网络重叠预检：接入网段撞宿主自己的网卡网络必须被点名（本机 eth0 172.27.6.7/20）
conflicts = rh._host_network_conflicts('172.27.6.7/20')
assert conflicts and any('eth0' in text for text in conflicts), conflicts
print('宿主网络重叠预检:', conflicts)

import target_admin as ta  # noqa: E402

handlers = [
    n
    for n in (
        'targets_categories_list',
        'targets_category_create',
        'targets_category_rename',
        'targets_category_delete',
        'targets_image_category',
    )
    if hasattr(ta, n)
]
print('类别端点处理函数:', handlers)
assert len(handlers) == 5
assert ta.CATEGORY_DEFAULTS == ('漏洞靶标', '攻击机', '网络设备', '基础服务节点')
# 容器操作互斥 + 停止宽限期（12-15）
assert ta._CONTAINER_STOP_TIMEOUT == 3
assert (
    hasattr(ta, '_container_lifecycle')
    and hasattr(ta, '_container_busy')
    and hasattr(ta, '_container_op_in_progress')
)
# 导入时间三级兜底（12-15）
assert ta._import_time(None, None, '2026-12-02 17:54:21 +0800 CST') == (
    '2026-12-02 17:54',
    'created',
)
assert ta._import_time('2026-12-01 10:00', '2026-12-02 10:00', None) == (
    '2026-12-01 10:00',
    'imported',
)
print('包内自检通过')
