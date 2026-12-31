alias c=clear
alias e=exit
alias rsy='rsync --recursive --inplace --times --compress -hP'

# VS Code
if type -q code
    alias co=code
end

# Python3
if type -q ipython
    alias py=ipython
else
    alias py=python3
end

# Neovim
if type -q nvim
    alias vi=nvim
end

# Git
alias gt='git status --short --branch'
alias ga='git add . && gt'
alias gc='git commit -a'
alias gs='if [ (git rev-parse --abbrev-ref HEAD) = main ]
    git remote | xargs -P0 -L1 git push
else
    git push
end && git pull'

# eza
if type -q eza
    alias l='eza --icons --color always'
    alias la='l -a'
    alias ll='l -lh --git'
    alias lla='ll -a'
    alias lt='l -T'
    alias llt='ll -T'
    alias lat='llt -a'
    alias llat='lla -T'
    alias ld='l -D'
    alias lad='ld -a'
    alias lld='ll -D'
    alias llad='lld -a'
end

# Kitty; machines reached by SSH may lack `kitten`
if test "$TERM" = xterm-kitty; and command -q kitten
    alias icat='kitten icat'
    alias ssh='kitten ssh'
end
