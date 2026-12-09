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
        collections="${XDG_CACHE_HOME:-$HOME/.cache}/ansible-role/collections/$key"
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

# Child signals must not reparent workers before our trap freezes the tree.
case "$AR_SOURCE" in
    git+*)
        if [ ! -d "$collections" ]; then
            mkdir -p "$(dirname "$collections")"
            mkdir "$stage"
            # errexit must stop here: an empty stage must never become a cache hit.
            ANSIBLE_COLLECTIONS_PATH="$stage" \
                env --block-signal=INT,TERM \
                uv run --isolated --no-project --with-requirements "$AR_REQUIREMENTS" \
                ansible-galaxy collection install --no-deps -p "$stage" \
                "$AR_SOURCE,$AR_REF" &
            child=$!
            wait "$child"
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
        ANSIBLE_COLLECTIONS_PATH="$collections" \
            env --block-signal=INT,TERM \
            uv run --isolated --no-project --with-requirements "$AR_REQUIREMENTS" \
            ansible-galaxy collection install --no-deps -p "$collections" "$AR_SOURCE" &
        child=$!
        wait "$child"
        ;;
esac

set -- "$AR_PLAYBOOK" -i "$work/inventory.json"
if [ -n "$AR_LIMIT" ]; then
    set -- "$@" --limit "@$work/limit"
fi
ANSIBLE_COLLECTIONS_PATH="$collections" \
    env --block-signal=INT,TERM \
    uv run --isolated --no-project --with-requirements "$AR_REQUIREMENTS" \
    ansible-playbook "$@" -e "@$work/vars.json" &
child=$!
wait "$child"
