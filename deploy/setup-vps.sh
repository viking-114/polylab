#!/usr/bin/env bash
# VPS 一次性部署。假设 Ubuntu 22.04+。
set -euo pipefail

sudo useradd -r -s /bin/false polylab 2>/dev/null || true
sudo mkdir -p /opt/polylab /var/log/polylab
sudo chown -R polylab:polylab /opt/polylab /var/log/polylab

cd /opt/polylab
# 用调用者(root)的凭据 clone: 私有仓库要靠 root 的 deploy key。
# 不能用 sudo -u polylab —— 那是 -r -s /bin/false 的系统账号, 没有 home,
# 也就没有 ~/.ssh, SSH 认证无从谈起。
sudo git clone "${REPO_URL:?请设置 REPO_URL}" .
sudo python3 -m venv venv
sudo ./venv/bin/pip install -r requirements.txt

# data/ 在 .gitignore 里, clone 后不存在。而 unit 的 ReadWritePaths 指向它 ——
# 路径不存在 systemd 会在建挂载命名空间时直接让 unit 启动失败。
sudo mkdir -p /opt/polylab/data

# 装完再整体移交。采集器只需读代码, 写只发生在 data/ 和日志目录。
sudo chown -R polylab:polylab /opt/polylab /var/log/polylab

sudo cp deploy/polylab-collector.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now polylab-collector

echo "已启动。看日志: journalctl -u polylab-collector -f"
