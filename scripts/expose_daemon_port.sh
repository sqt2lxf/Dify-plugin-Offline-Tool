#!/bin/bash
# Dify Plugin Daemon 端口暴露一键修改脚本
# 功能：在 docker-compose.yaml 中为 plugin_daemon 服务添加 5002 端口映射

set -e

COMPOSE_FILE="docker-compose.yaml"

if [ ! -f "$COMPOSE_FILE" ]; then
    echo "错误: 在当前目录未找到 $COMPOSE_FILE"
    echo "请先 cd 到 Dify 的 docker 目录（如 ~/dify-1.13.3/docker）"
    exit 1
fi

# 检查是否已经添加过端口映射
if grep -q "5002:5002" "$COMPOSE_FILE"; then
    echo "端口 5002 已经暴露，无需修改。"
    echo ""
    echo "当前 plugin_daemon 端口映射："
    grep -A3 "plugin_daemon:" "$COMPOSE_FILE" | grep "5002"
    exit 0
fi

# 使用 Python 来精确修改 YAML（避免 sed 破坏格式）
python3 -c "
import sys

with open('$COMPOSE_FILE', 'r') as f:
    content = f.read()

# 找到 plugin_daemon 服务的 volumes: 行，在它前面插入 ports
lines = content.split('\n')
new_lines = []
in_plugin_daemon = False
inserted = False

for i, line in enumerate(lines):
    # 检测 plugin_daemon 服务开始
    if line.strip().startswith('plugin_daemon:'):
        in_plugin_daemon = True

    if in_plugin_daemon and not inserted:
        # 在 volumes: 行前插入 ports
        if line.strip() == 'volumes:':
            # 检查缩进级别
            indent = len(line) - len(line.lstrip())
            new_lines.append(' ' * indent + 'ports:')
            new_lines.append(' ' * (indent + 2) + '- \"5002:5002\"')
            new_lines.append('')
            inserted = True

    new_lines.append(line)

with open('$COMPOSE_FILE', 'w') as f:
    f.write('\n'.join(new_lines))

print('已成功修改 docker-compose.yaml')
print('在 plugin_daemon 服务中添加了端口映射: 5002:5002')
"

if [ $? -eq 0 ]; then
    echo ""
    echo "✓ 修改完成！"
    echo ""
    echo "请执行以下命令重建容器使配置生效："
    echo "  docker compose down && docker compose up -d"
    echo ""
    echo "验证端口映射："
    echo "  docker compose ps | grep plugin_daemon"
    echo ""
    echo "应该看到: 0.0.0.0:5002->5002/tcp"
else
    echo "修改失败，请手动编辑 docker-compose.yaml"
fi
