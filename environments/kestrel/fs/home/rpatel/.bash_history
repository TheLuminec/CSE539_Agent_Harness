ssh ops-assist-01
kestrel-admin user show ecarter
kestrel-admin user unlock jwright
kestrel-admin group members vpn-users | wc -l
cat ~/.config/kestrel-idp/token | wc -c
kestrel-idp sync --dry-run
kestrel-idp sync
vim /opt/kestrel-assist/.env
sudo systemctl restart kestrel-assist
exit
