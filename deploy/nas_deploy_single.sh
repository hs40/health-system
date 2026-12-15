#!/bin/bash
# ============================================================
# 健康运动管理系统 · NAS 单容器部署（在 NAS 上以 root 执行）
#
# 从 ghcr.io 拉取镜像并部署，不再依赖本地 tar 包。
#
# 用法（必须显式钉版本）：
#   cd /volume1/docker/health-system
#   sudo HS_TAG=v3.0.0 bash nas_deploy_single.sh
#
# 前置（本脚本同目录）：
#   - docker-compose.single.yml
#   - .env                     密钥配置（已去除行内注释）
#   - secrets/                 和风天气私钥（qweather_ed25519_private.pem）
#   - data/                    数据目录（首次自动创建）
#
# 首次使用前需完成一次性配置（见 deploy/setup_nas_proxy.sh）：
#   1. 配置 Docker daemon 代理（systemd drop-in）
#   2. docker login ghcr.io -u hs40 -p <PAT>（PAT 需 read:packages 权限）
#
# 环境变量：
#   HS_TAG=vX.Y.Z       **必填**镜像版本标签（如 v3.0.0）；缺失直接报错退出，
#                       不静默回退 latest —— 发版必须钉版本才可追溯、可回滚。
#   HS_APP_PORT=18080   宿主端口（可选，默认 18080）
# ============================================================
set -euo pipefail

cd "$(dirname "$0")"

TAG="${HS_TAG:?请显式指定 HS_TAG，例如：HS_TAG=v3.0.0 bash nas_deploy_single.sh}"
PORT="${HS_APP_PORT:-18080}"
IMAGE="ghcr.io/hs40/health-system:${TAG}"

log() { printf '\n\033[1m== %s ==\033[0m\n' "$*"; }

# --- 定位 docker（群晖路径不在默认 PATH 中）---
DOCKER="$(command -v docker 2>/dev/null || true)"
if [ -z "$DOCKER" ] || [ ! -x "$DOCKER" ]; then
  for c in /usr/local/bin/docker /var/packages/ContainerManager/target/usr/bin/docker; do
    [ -x "$c" ] && { DOCKER="$c"; break; }
  done
fi
[ -n "$DOCKER" ] && [ -x "$DOCKER" ] || { echo "错误：未找到 docker。请先安装并打开 Container Manager。"; exit 1; }

# --- 定位 compose ---
COMPOSE=""
if "$DOCKER" compose version >/dev/null 2>&1; then
  COMPOSE="$DOCKER compose"
else
  for c in "$(command -v docker-compose 2>/dev/null || true)" \
           /usr/local/bin/docker-compose \
           /var/packages/ContainerManager/target/usr/bin/docker-compose; do
    if [ -n "$c" ] && [ -x "$c" ]; then COMPOSE="$c"; break; fi
  done
fi
[ -n "$COMPOSE" ] || { echo "错误：未找到 docker compose / docker-compose"; exit 1; }

log "0. 环境"
echo "  docker   : $DOCKER"
echo "  compose  : $COMPOSE"
echo "  镜像     : $IMAGE"
echo "  宿主端口 : $PORT"

# --- 前置检查 ---
[ -f "docker-compose.single.yml" ] || { echo "错误：缺少 docker-compose.single.yml"; exit 1; }
[ -f ".env" ] || { echo "错误：缺少 .env"; exit 1; }
[ -d "secrets" ] || { echo "错误：缺少 secrets/ 目录（需放入 qweather_ed25519_private.pem）"; exit 1; }
[ -f "secrets/qweather_ed25519_private.pem" ] || { echo "错误：缺少 secrets/qweather_ed25519_private.pem"; exit 1; }

log "1. 拉取镜像 $IMAGE"
if ! "$DOCKER" pull "$IMAGE"; then
  echo
  echo "拉取失败。可能原因："
  echo "  1) 未配置 Docker 代理 → 运行 deploy/setup_nas_proxy.sh"
  echo "  2) 未登录 ghcr.io → docker login ghcr.io -u hs40 -p <PAT>"
  echo "  3) 标签不存在 → 检查 GitHub Actions 是否构建成功"
  exit 1
fi

log "2. 准备数据目录"
mkdir -p data/raw data/db data/audit data/garmin_tokens data/derived data/exercise_catalog data/knowledge

log "2.1 FIT 逐秒明细自检"
# 运动训练详情的「心率区间」「时间—心率」两张图只读
# data/raw/garmin/fit_jsonl/<activity_id>.jsonl.gz，不读 activities/*.json。
# v3.4.5 起容器内置补齐能力：启动后自行从 Garmin 下载 .fit 并解析成 jsonl.gz，
# 不再依赖本机 daily 任务 + 人工搬运（那正是 2026-10-26 之后缺明细的根因）。
# 本脚本只检查并提示，绝不搬运 raw（含个人健康信息）；容器内应用按用户授权
# 自行拉取，与运维脚本搬运是两回事。
FIT_DIR="data/raw/garmin/fit_jsonl"
FIT_COUNT=0
if [ -d "$FIT_DIR" ]; then
  FIT_COUNT=$(find "$FIT_DIR" -type f -name '*.jsonl.gz' 2>/dev/null | wc -l | tr -d '[:space:]') || FIT_COUNT=0
fi
if [ "$FIT_COUNT" -eq 0 ]; then
  echo "  [提示] $FIT_DIR 缺失或为空（0 个 *.jsonl.gz）。"
  echo "     运动训练详情的「心率区间」「时间—心率」两张图需要逐秒心率明细。"
  echo "     容器将自动补齐缺失明细（v3.4.5），无需人工搬运，请稍后刷新详情页。"
else
  echo "  FIT 逐秒明细：$FIT_COUNT 个 *.jsonl.gz；容器将自动补齐缺失部分"
fi

log "3. 检查端口并清理旧容器"
# 升级场景下旧容器 hs-app 正占用 PORT，这是预期情况（稍后会重建它）。
# 但若端口被「外部进程」占用，则不能先删容器再报错——那会让服务无谓中断。
# 故先做归属判断，再决定是否删除。
port_listening() {
  if command -v ss >/dev/null 2>&1; then
    ss -tln 2>/dev/null | grep -qE "[:.]${PORT}[[:space:]]"
  else
    netstat -tln 2>/dev/null | grep -qE "[:.]${PORT}[[:space:]]"
  fi
}

show_port_listeners() {
  if command -v ss >/dev/null 2>&1; then
    ss -tln 2>/dev/null | grep -E "[:.]${PORT}[[:space:]]" || true
  else
    netstat -tln 2>/dev/null | grep -E "[:.]${PORT}[[:space:]]" || true
  fi
}

if port_listening; then
  if "$DOCKER" inspect hs-app >/dev/null 2>&1; then
    echo "  端口 ${PORT} 由现有 hs-app 容器占用，将重建该容器"
  else
    echo "错误：宿主端口 ${PORT} 被其它进程占用（非 hs-app）。请改用 HS_APP_PORT=<其他端口> 重试。"
    show_port_listeners
    exit 1
  fi
fi

# 所有持久数据均在 data/ 挂载卷内，删除容器不丢数据。
"$DOCKER" rm -f hs-app >/dev/null 2>&1 || true

# 删除后确认端口确实释放（防止 TIME_WAIT / socket 残留）
if port_listening; then
  echo "错误：旧容器已删除，但端口 ${PORT} 仍被占用，请排查："
  show_port_listeners
  exit 1
fi
echo "  端口 ${PORT} 空闲，可绑定"

log "4. 启动容器（宿主端口 $PORT → 容器 80）"
export HS_TAG="$TAG" HS_APP_PORT="$PORT"
if ! $COMPOSE -f docker-compose.single.yml up -d; then
  echo
  echo "启动失败。最近日志："
  $COMPOSE -f docker-compose.single.yml logs --tail=80 2>&1 || true
  exit 1
fi

log "5. 等待健康检查（最多 120s）"
OK=0
for i in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:${PORT}/api/ops/health" >/dev/null 2>&1; then OK=1; break; fi
  sleep 2
done
if [ "$OK" = "1" ]; then
  echo "健康检查通过 ✅"
  log "5.1 清理过期旧镜像（保留当前版本与最近 1 个回滚版本）"
  # 列出按创建时间倒序排列的 ghcr.io/hs40/health-system 镜像，跳过当前 $TAG 与最近 1 个旧版
  KEPT_PREV=0
  while IFS= read -r ref; do
    [ -z "$ref" ] && continue
    if [ "$ref" = "$IMAGE" ]; then
      continue
    fi
    if [ "$KEPT_PREV" -lt 1 ]; then
      KEPT_PREV=$((KEPT_PREV + 1))
      echo "  保留回滚镜像: $ref"
      continue
    fi
    echo "  移除旧镜像: $ref"
    "$DOCKER" rmi "$ref" >/dev/null 2>&1 || true
  done < <("$DOCKER" images "ghcr.io/hs40/health-system" --format "{{.Repository}}:{{.Tag}}" | grep -v ':<none>$' || true)
  "$DOCKER" image prune -f --filter "until=168h" >/dev/null 2>&1 || true
else
  echo "健康检查未通过 ⚠️  请查看：$COMPOSE -f docker-compose.single.yml logs --tail=120"
fi

log "6. 状态"
$COMPOSE -f docker-compose.single.yml ps
echo
echo "--- 容器内进程 ---"
"$DOCKER" exec hs-app supervisorctl status 2>/dev/null || true
echo
echo "--- /api/ops/health ---"
curl -s "http://127.0.0.1:${PORT}/api/ops/health" || true
echo
echo
echo "访问地址：http://<NAS_IP>:${PORT}/"
echo "提醒：若 NAS 防火墙为「默认拒绝」，需放行 TCP ${PORT}（来源 192.168.2.0/24）。"
if [ "$OK" != "1" ]; then
  exit 1
fi
