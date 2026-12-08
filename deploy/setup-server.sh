#!/usr/bin/env bash
# Prepare a fresh Ubuntu 24.04 Droplet for Case Room. Run ONCE, as root, on the server:
#
#   curl -fsSLO https://raw.githubusercontent.com/vutr2/Case_room_AI/main/deploy/setup-server.sh
#   less setup-server.sh            # read it first
#   bash setup-server.sh
#
# What it does (docs/DEPLOY_DIGITALOCEAN.md, step 5):
# - security updates now and automatically later (unattended-upgrades);
# - firewall: only SSH, HTTP and HTTPS reach the server;
# - Docker Engine with the compose plugin (Docker's own apt repository);
# - a 2 GB swap file (the Droplet has 4 GB; image pulls and the seed need headroom);
# - a "deploy" user that may run Docker, with the SSH keys root was given, and no password;
# - the deployment folder /opt/case-room/deploy, owned by "deploy".
# Running it again is safe: every step checks first.
set -euo pipefail

[[ "$(id -u)" -eq 0 ]] || { echo "Run as root." >&2; exit 1; }
DEPLOY_USER="${DEPLOY_USER:-deploy}"
APP_DIR="/opt/case-room"
export DEBIAN_FRONTEND=noninteractive

echo "==> system updates"
apt-get update -q
apt-get upgrade -y -q
apt-get install -y -q ca-certificates curl gnupg ufw unattended-upgrades git
dpkg-reconfigure -f noninteractive unattended-upgrades

echo "==> firewall: SSH, HTTP, HTTPS only"
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 443/udp
ufw --force enable

echo "==> Docker"
if ! command -v docker >/dev/null; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker

echo "==> swap (2 GB)"
if ! swapon --show | grep -q /swapfile; then
  fallocate -l 2G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi
sysctl -q -w vm.swappiness=10
echo 'vm.swappiness=10' > /etc/sysctl.d/99-case-room.conf

echo "==> user $DEPLOY_USER"
if ! id "$DEPLOY_USER" >/dev/null 2>&1; then
  adduser --disabled-password --gecos "" "$DEPLOY_USER"
fi
usermod -aG docker "$DEPLOY_USER"
install -d -m 700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "/home/$DEPLOY_USER/.ssh"
if [[ -f /root/.ssh/authorized_keys ]]; then
  # The keys added when the Droplet was created; add the GitHub deploy key later (the guide shows how).
  touch "/home/$DEPLOY_USER/.ssh/authorized_keys"
  sort -u /root/.ssh/authorized_keys "/home/$DEPLOY_USER/.ssh/authorized_keys" -o "/home/$DEPLOY_USER/.ssh/authorized_keys"
  chown "$DEPLOY_USER:$DEPLOY_USER" "/home/$DEPLOY_USER/.ssh/authorized_keys"
  chmod 600 "/home/$DEPLOY_USER/.ssh/authorized_keys"
fi

echo "==> SSH: keys only"
cat > /etc/ssh/sshd_config.d/99-case-room.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
EOF
systemctl reload ssh || systemctl reload sshd || true

echo "==> deployment folder"
install -d -m 755 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$APP_DIR"
if [[ ! -d "$APP_DIR/.git" ]]; then
  sudo -u "$DEPLOY_USER" git clone --depth 1 https://github.com/vutr2/Case_room_AI.git "$APP_DIR"
fi
install -d -m 700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$APP_DIR/deploy/certs"

echo "==> ready. Next, as $DEPLOY_USER (docs/DEPLOY_DIGITALOCEAN.md, step 6):"
echo "    cd $APP_DIR/deploy && ./init-env.sh && nano .env"
echo "    put the database CA certificate in $APP_DIR/deploy/certs/do-ca.crt"
