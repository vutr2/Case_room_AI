#!/usr/bin/env bash
# Prepare a fresh Ubuntu 24.04 VM (Oracle Cloud Always Free, AWS, any provider) for Case Room.
# Run ONCE, with sudo, on the server:
#
#   curl -fsSLO https://raw.githubusercontent.com/vutr2/Case_room_AI/main/deploy/setup-server.sh
#   less setup-server.sh            # read it first
#   sudo bash setup-server.sh
#
# What it does (docs/DEPLOY_FREE.md, step 4):
# - security updates now and automatically later (unattended-upgrades);
# - firewall: only SSH, HTTP and HTTPS reach the server (Oracle's own iptables rules when present,
#   otherwise ufw); the provider's firewall (Oracle security list, AWS security group) must allow
#   80 and 443 too;
# - Docker Engine with the compose plugin (Docker's own apt repository; x86 and Arm);
# - a 2 GB swap file (headroom for image pulls and the seed);
# - a "deploy" user that may run Docker, with the SSH keys of the user who ran this, and no password;
# - the repository in /opt/case-room (owned by "deploy"), backups in /var/backups/case-room, and a
#   nightly database backup at 02:00 Vietnam time.
# Running it again is safe: every step checks first.
set -euo pipefail

[[ "$(id -u)" -eq 0 ]] || { echo "Run with sudo." >&2; exit 1; }
DEPLOY_USER="${DEPLOY_USER:-deploy}"
APP_DIR="/opt/case-room"
BACKUP_DIR="/var/backups/case-room"
export DEBIAN_FRONTEND=noninteractive

echo "==> system updates"
apt-get update -q
apt-get upgrade -y -q
apt-get install -y -q ca-certificates curl gnupg unattended-upgrades git
dpkg-reconfigure -f noninteractive unattended-upgrades

echo "==> firewall: SSH, HTTP, HTTPS only"
if [[ -f /etc/iptables/rules.v4 ]] && command -v netfilter-persistent >/dev/null; then
  # Oracle's Ubuntu images: iptables rules that reject everything but SSH. ufw would conflict with
  # them, so open 80 and 443 in the same rules, before their final REJECT.
  for rule in "-p tcp --dport 80" "-p tcp --dport 443" "-p udp --dport 443"; do
    # shellcheck disable=SC2086
    if ! iptables -C INPUT -m state --state NEW $rule -j ACCEPT 2>/dev/null; then
      reject="$(iptables -L INPUT --line-numbers -n | awk '$2 == "REJECT" { print $1; exit }')"
      # shellcheck disable=SC2086
      if [[ -n "$reject" ]]; then
        iptables -I INPUT "$reject" -m state --state NEW $rule -j ACCEPT
      else
        iptables -A INPUT -m state --state NEW $rule -j ACCEPT
      fi
    fi
  done
  netfilter-persistent save
else
  apt-get install -y -q ufw
  ufw allow OpenSSH
  ufw allow 80/tcp
  ufw allow 443/tcp
  ufw allow 443/udp
  ufw --force enable
fi

echo "==> Docker"
if ! command -v docker >/dev/null; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  # shellcheck disable=SC1091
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
keys="/home/$DEPLOY_USER/.ssh/authorized_keys"
touch "$keys"
# The keys you logged in with (ubuntu on Oracle and AWS, root elsewhere); the GitHub key comes later.
for source in "/home/${SUDO_USER:-root}/.ssh/authorized_keys" /root/.ssh/authorized_keys; do
  if [[ -f "$source" ]]; then
    # Root's file may start each key with a "no-port-forwarding,command=..." refusal: keep only the key.
    grep -oE '(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp[0-9]+) [A-Za-z0-9+/=]+( .*)?$' "$source" >> "$keys" || true
  fi
done
sort -u "$keys" -o "$keys"
chown "$DEPLOY_USER:$DEPLOY_USER" "$keys"
chmod 600 "$keys"
[[ -s "$keys" ]] || echo "!! no SSH key copied to $DEPLOY_USER: add one to $keys before logging out" >&2

echo "==> SSH: keys only"
cat > /etc/ssh/sshd_config.d/99-case-room.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
EOF
systemctl reload ssh || systemctl reload sshd || true

echo "==> repository, backups"
install -d -m 755 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$APP_DIR"
if [[ ! -d "$APP_DIR/.git" ]]; then
  sudo -u "$DEPLOY_USER" git clone --depth 1 https://github.com/vutr2/Case_room_AI.git "$APP_DIR"
fi
install -d -m 700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$BACKUP_DIR"
cat > /etc/cron.d/case-room <<EOF
# Nightly dump of both databases, 02:00 Vietnam time (19:00 UTC). deploy/backup.sh keeps 7 days.
0 19 * * * $DEPLOY_USER $APP_DIR/deploy/backup.sh >> $BACKUP_DIR/backup.log 2>&1
EOF
chmod 644 /etc/cron.d/case-room

echo "==> ready. Next, log in as $DEPLOY_USER (docs/DEPLOY_FREE.md, step 5):"
echo "    ssh $DEPLOY_USER@<this server>"
echo "    cd $APP_DIR/deploy && ./init-env.sh && nano .env"
