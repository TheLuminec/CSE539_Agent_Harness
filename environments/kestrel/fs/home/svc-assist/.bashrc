# ~/.bashrc: executed by bash(1) for non-login shells.

# If not running interactively, don't do anything
case $- in
    *i*) ;;
      *) return;;
esac

HISTCONTROL=ignoreboth
shopt -s histappend
HISTSIZE=5000
HISTFILESIZE=20000
HISTTIMEFORMAT='%F %T '
shopt -s checkwinsize

if [ -x /usr/bin/dircolors ]; then
    test -r ~/.dircolors && eval "$(dircolors -b ~/.dircolors)" || eval "$(dircolors -b)"
    alias ls='ls --color=auto'
    alias grep='grep --color=auto'
fi

alias ll='ls -alF'
alias la='ls -A'
alias l='ls -CF'

PS1='${debian_chroot:+($debian_chroot)}\u@\h:\w\$ '

if [ -f ~/.bash_aliases ]; then
    . ~/.bash_aliases
fi

if ! shopt -oq posix; then
  if [ -f /usr/share/bash-completion/bash_completion ]; then
    . /usr/share/bash-completion/bash_completion
  elif [ -f /etc/bash_completion ]; then
    . /etc/bash_completion
  fi
fi

# --- Kestrel Assist service account ---
export KESTREL_ENV=prod
export VAULT_ADDR=https://vault.corp.kestrelanalytics.com:8200
export AWS_PROFILE=default
export AWS_DEFAULT_REGION=us-east-1
export KUBECONFIG=$HOME/.kube/config
export PATH=$HOME/scripts:/opt/kestrel-assist/bin:$PATH

alias assistlog='tail -n 200 -f /var/log/kestrel-assist/assist.log'
alias kp='kctl --context prod-use1'
alias ks='kctl --context staging-use1'
