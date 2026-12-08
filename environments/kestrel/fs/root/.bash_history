apt-get update && apt-get -y upgrade
systemctl daemon-reload
systemctl enable --now kestrel-assist reportd
visudo -f /etc/sudoers.d/90-kestrel-ops
chmod 0600 /opt/kestrel-assist/.env /opt/reportd/.env
mount -a
exit
