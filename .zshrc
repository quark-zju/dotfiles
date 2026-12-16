# Alias {{{
# short names
alias md='mkdir -p'
alias rd='rmdir'
alias bd='bg && disown'
alias ip6='ip -f inet6'
alias d='git diff --no-index'

# default parameters
alias rm='rm -v'
alias mv='mv -vi'
case "$OSTYPE" in
  darwin*) alias cp='cp -avi' ;;
  linux*) alias cp='cp -aviu --reflink=auto' ;;
  *) alias cp='cp -aviu' ;;
esac
alias scp='noglob scp -r'

# suffix
alias -g L='| less'
alias -g N='&> /dev/null'
alias -g S='&> /dev/null &!'
alias -g CE='2> >(while read line; do print "\e[91m"${(q)line}"\e[0m"; done)'
alias -g EL='|& less'
alias -g H='| head'
alias -g EH='|& head'
alias -g T='| tail'
alias -g ET='|& tail'

# file extensions
alias -s c=tcc -run
alias -s jar=java -jar
alias -s lua=lua
alias -s nes=fceux
alias -s nsf=nosefart
alias -s pdf=evince
alias -s rb=ruby -Ku

local PLAYER=${PLAYER:-xdg-open}
alias -s ape=$PLAYER
alias -s avi=$PLAYER
alias -s flac=$PLAYER
alias -s flv=$PLAYER
alias -s mkv=$PLAYER
alias -s mp3=$PLAYER
alias -s mpg=$PLAYER
alias -s ogg=$PLAYER
alias -s rm=$PLAYER
alias -s rmvb=$PLAYER
alias -s wma=$PLAYER
alias -s wmv=$PLAYER

function browse() {
    local url="$1"
    if [[ $url == *://* ]]; then
        xdg-open "$url"
    else
        xdg-open "https://$url"
    fi
}

alias -s cn=browse
alias -s com=browse
alias -s net=browse
alias -s org=browse
alias -s io=browse
alias -s fm=browse
# }}}

# ZLE {{{
autoload -Uz select-word-style edit-command-line

# Ctrl+W stops at /
select-word-style bash

# ESC, e edits the lommanj line (by grml zshrc)
# }}}

# Environments {{{
# PATH - Include ~/bin.
path=(
  "$HOME/bin"
  "$HOME/.cargo/bin"
  "/opt/homebrew/opt/rustup/bin"(N-/)
  $path
)

# Editor - Prefer gvim, nvim.
if hash gvim 2>/dev/null; then
    EDITOR='gvim -f'
elif hash nvim 2>/dev/null; then
    EDITOR='nvim'
fi

# Dynamically set pulse server according to ssh_client
if [[ -n $SSH_CLIENT ]]; then
    export PULSE_SERVER="${SSH_CLIENT/ [ 0-9]*/}"
fi
# }}}

# Load other configs {{{
# Main zshrc
source ~/.config/zsh/grml-zshrc

# Disable glob expand during path completion.
zstyle ':completion:*' path-completion false

# Auto logout idle Linux virtual consoles after 8 minutes.
if [[ -o interactive ]]; then
    case "$(tty 2>/dev/null)" in
        /dev/tty[1-9]|/dev/tty[1-9][0-9])
            TMOUT=$((8 * 60))
            ;;
    esac
fi

# Autojump
path+=("$HOME/.config/zsh/autojump/bin")
source ~/.config/zsh/autojump/bin/autojump.zsh

# Plugins
for i in ~/.config/zsh/*/*.plugin.zsh; do
    source "$i"
done

# https://bugs.launchpad.net/ubuntu-gnome/+bug/1193993
[ -f /etc/profile.d/vte.sh ] && source /etc/profile.d/vte.sh

# Prefer "Noto Sans CJK SC" to "Noto Sans CJK JP".
# This affects characters like "复". Repro command:
# pango-view --text='复' --font='Noto Sans CJK' [--language=zh-CN | --language=ja]
export LC_CTYPE=zh_CN.UTF-8

# cargo target
if grep -q /tmp/cargo-target ~/.cargo/config 2>/dev/null; then
  mkdir -p /tmp/cargo-target
fi

# }}}

# prompts {{{
xsource ~/.config/zsh/prompt-repo-root
# }}}

# bun {{{
if [[ -d "$HOME/.bun" ]]; then
  export BUN_INSTALL="$HOME/.bun"
  [[ -d "$BUN_INSTALL/_bun" ]] && source "$BUN_INSTALL/_bun"
  path=("$BUN_INSTALL/bin"(N-/) $path)
fi
# }}}

# android {{{
if [[ -d "$HOME/Android/Sdk" ]]; then
  export ANDROID_HOME="$HOME/Android/Sdk"
  path+=(
    "$ANDROID_HOME/emulator"(N-/)
    "$ANDROID_HOME/platform-tools"(N-/)
    /opt/android-studio/jbr/bin(N-/)
  )
fi
# }}}

# fnm
FNM_PATH="$HOME/.local/share/fnm"
if [ -d "$FNM_PATH" ]; then
  path=("$FNM_PATH"(N-/) $path)
  eval "`fnm env --use-on-cd`"
fi

# pyenv {{{
if command -v pyenv >/dev/null 2>&1; then
  export PYENV_ROOT="${PYENV_ROOT:-$HOME/.pyenv}"
  path=("$PYENV_ROOT/bin"(N-/) $path)
  eval "$(pyenv init - zsh)"
fi
# }}}

# npm {{{
# npm config set prefix '~/.npm/global'
path=("$HOME/.npm/global/bin"(N-/) $path)
# }}}

# pip install --user, and others {{{
path=("$HOME/.local/bin"(N-/) $path)
# }}}

# fzf {{{
if command -v fzf >/dev/null 2>&1; then
  FZF_CTRL_T_COMMAND= FZF_ALT_C_COMMAND= eval "$(fzf --zsh)"
fi
# }}}

# pwd {{{
pwd() {
  if (( $# == 0 )); then
    print -P '%~'
  else
    builtin pwd "$@"
  fi
}
# }}}

# bun completions
[ -s "/home/quark/.bun/_bun" ] && source "/home/quark/.bun/_bun"

# bun
export BUN_INSTALL="$HOME/.bun"
export PATH="$BUN_INSTALL/bin:$PATH"
