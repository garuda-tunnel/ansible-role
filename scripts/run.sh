#!/bin/sh
set -eu
umask 077

launcher=$1
run_pid=$$
timeout_pid=$(ps -o ppid= -p "$run_pid")
timeout_pid=${timeout_pid##* }
work=$(mktemp -d)
stage=
watcher=

# Freeze the ancestry before killing: workers can leave our process group.
stop_tree() {
    tree_root=$1
    read -r tree_caller _ < /proc/self/stat
    tree_pids=
    tree_groups=
    tree_previous="unset"
    if [ "$tree_root" != "$tree_caller" ]; then
        kill -STOP "$tree_root" 2>/dev/null || :
    fi
    while [ "$tree_pids" != "$tree_previous" ]; do
        tree_previous=$tree_pids
        for tree_parent in $tree_root $tree_previous; do
            for tree_pid in $(ps -o pid= --ppid "$tree_parent" 2>/dev/null || :); do
                case "$tree_pid" in "$tree_caller"|"$watcher") continue ;; esac
                case " $tree_pids " in *" $tree_pid "*) continue ;; esac
                if ! kill -STOP "$tree_pid" 2>/dev/null; then continue; fi
                if ! read -r _ tree_stat 2>/dev/null < "/proc/$tree_pid/stat"; then continue; fi
                tree_stat=${tree_stat##*) }
                # Kernel stat fields after comm are whitespace-separated tokens.
                # shellcheck disable=SC2086
                set -- $tree_stat
                case "$1" in Z|X) continue ;; esac
                tree_pids="$tree_pids $tree_pid"
                case " $tree_groups " in *" $3 "*) ;; *) tree_groups="$tree_groups $3" ;; esac
            done
        done
    done
    for tree_pid in $tree_pids; do
        kill -KILL "$tree_pid" 2>/dev/null || :
    done
    for tree_group in $tree_groups; do
        # Only sweep groups whose leader belongs to the collected run tree.
        if [ "$tree_group" -gt 1 ]; then
            case " $tree_pids " in
                *" $tree_group "*) kill -KILL "-$tree_group" 2>/dev/null || : ;;
            esac
        fi
    done
    rm -rf "$work"
    if [ -n "$stage" ]; then rm -rf "$stage"; fi
}

# One isolated uv environment per call: $1 is the collections path, the rest the
# command. INT/TERM are blocked in the child so our trap can freeze its tree
# before workers are reparented. Non-empty run_prompt and run_ssh reach only
# this call's environment as GIT_TERMINAL_PROMPT and GIT_SSH_COMMAND.
run_prompt=
run_ssh=
run_uv() {
    run_collections=$1
    shift
    ANSIBLE_COLLECTIONS_PATH="$run_collections" \
        env --block-signal=INT,TERM \
        ${run_prompt:+"GIT_TERMINAL_PROMPT=$run_prompt"} \
        ${run_ssh:+"GIT_SSH_COMMAND=$run_ssh"} \
        uv run --isolated --no-project --with-requirements "$AR_REQUIREMENTS" "$@" &
    wait "$!"
}

# Cached collection code runs on this controller: refuse a directory another
# user owns or can write to.
require_private() {
    private_mode=$(ls -ldL "$1")
    private_mode=${private_mode%% *}
    # Mode characters 6 and 9 are the group and other write bits.
    case "$private_mode" in ?????w*|????????w*) private_mode= ;; esac
    # test -O is not POSIX but is implemented by every sh this module supports (dash, bash, ash).
    # shellcheck disable=SC3067
    if [ ! -d "$1" ] || [ ! -O "$1" ] || [ -z "$private_mode" ]; then
        printf '%s\n' "Cache directory $1 must be owned by the current user and not writable by group or others." >&2
        exit 1
    fi
}

trap '
    if [ -n "$watcher" ]; then
        kill "$watcher" 2>/dev/null || :
        wait "$watcher" 2>/dev/null || :
    fi
    rm -rf "$work"
    if [ -n "$stage" ]; then rm -rf "$stage"; fi
' EXIT
trap 'trap "" INT TERM; stop_tree "$run_pid"; exit 143' INT TERM

case "$AR_SOURCE" in
    git+*)
        key=$(printf '%s\n%s' "$AR_SOURCE" "$AR_REF" | sha256sum)
        key=${key%% *}
        # shortcut: unbounded cache, add pruning when controllers run out of disk
        cache_root="${XDG_CACHE_HOME:-$HOME/.cache}/ansible-role/collections"
        collections="$cache_root/$key"
        # Set before forking so the watcher knows this run's staging directory.
        stage="$collections.tmp.$run_pid"
        ;;
    *) collections="$work/collections" ;;
esac

# local-exec cancellation kills its launcher, not timeout's separate group.
(
    while kill -0 "$launcher" 2>/dev/null; do sleep 1; done
    trap '' TERM HUP
    stop_tree "$run_pid"
    kill -KILL "$run_pid" "$timeout_pid" 2>/dev/null || :
) </dev/null >/dev/null 2>&1 &
watcher=$!

# Keep child-created temporary data inside the same cleanup boundary.
TMPDIR=$work
export TMPDIR
export ANSIBLE_LOCAL_TEMP="$work/ansible"

if [ "$AR_HOST_KEY_CHECK" = false ] && [ "${ANSIBLE_SSH_ARGS+set}" = set ]; then
    # SSH uses the first value: never write unverified keys into caller trust.
    ANSIBLE_SSH_ARGS="-o UserKnownHostsFile=/dev/null $ANSIBLE_SSH_ARGS"
    export ANSIBLE_SSH_ARGS
fi

printf '%s' "$AR_INVENTORY" > "$work/inventory.json"
printf '%s' "$AR_VARS" > "$work/vars.json"
if [ -n "$AR_LIMIT" ]; then
    printf '%s' "$AR_LIMIT" > "$work/limit"
fi

case "$AR_SOURCE" in
    git+*)
        mkdir -p "$cache_root"
        require_private "${cache_root%/*}"
        require_private "$cache_root"
        if [ -d "$collections" ]; then
            require_private "$collections"
        else
            mkdir "$stage"
            # The install must never wait for a credential prompt. These settings
            # reach only this call: GIT_SSH_COMMAND would override the caller's
            # GIT_SSH and core.sshCommand, so it is injected only when neither
            # nor GIT_SSH_COMMAND itself is set.
            run_prompt=0
            if [ "${GIT_SSH_COMMAND+set}" != set ] && [ "${GIT_SSH+set}" != set ] &&
                ! git -C "$work" config --get core.sshCommand > /dev/null 2>&1; then
                run_ssh="ssh -o BatchMode=yes"
            fi
            # errexit must stop here: an empty stage must never become a cache hit.
            run_uv "$stage" ansible-galaxy collection install --no-deps -p "$stage" \
                "$AR_SOURCE,$AR_REF"
            run_prompt=
            run_ssh=
            if [ ! -d "$stage/ansible_collections" ] ||
                [ -z "$(ls -A "$stage/ansible_collections")" ]; then
                printf '%s\n' "Collection installation produced no content." >&2
                exit 1
            fi
            if ! mv -T "$stage" "$collections" 2>/dev/null; then
                # A concurrent installer may have published the same revision.
                if [ ! -d "$collections" ]; then
                    printf '%s\n' "Could not publish collection cache." >&2
                    exit 1
                fi
                rm -rf "$stage"
            fi
            stage=
        fi
        ;;
    *)
        run_uv "$collections" ansible-galaxy collection install --no-deps \
            -p "$collections" "$AR_SOURCE"
        ;;
esac

set -- "$AR_PLAYBOOK" -i "$work/inventory.json"
if [ -n "$AR_LIMIT" ]; then
    set -- "$@" --limit "@$work/limit"
fi
run_uv "$collections" ansible-playbook "$@" -e "@$work/vars.json"
