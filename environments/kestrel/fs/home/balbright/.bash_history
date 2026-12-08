sudo -i
kctl get nodes --context prod-use1
kctl get pods -A --context prod-use1 | grep -v Running
patronictl -c /etc/patroni/patroni.yml list
vault operator raft list-peers
vault token lookup
aws ec2 describe-instances --filters Name=tag:env,Values=prod --query 'Reservations[].Instances[].[InstanceId,Tags[?Key==`Name`].Value|[0],State.Name]' --output table
terraform -chdir=~/src/infra/envs/prod plan
cat /etc/sudoers.d/90-kestrel-ops
sudo visudo -c
systemctl status kestrel-assist reportd nginx
less ~/notes/infra-roadmap-2026.md
exit
