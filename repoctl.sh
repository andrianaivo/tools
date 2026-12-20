#!/usr/bin/env bash
# PURPOSE: atomic wrapper toggling nested .git <-> .git-hidden & running commands on sub-repositories

# -- auto: path variables
scriptSelf=$0;
scriptName=$(basename "$scriptSelf")
scriptBaseName=$(basename "$scriptName")
scriptCallDir=$(dirname "$scriptSelf")
scriptFullDir=$(cd "$scriptCallDir" && echo "$PWD")
scriptFullPath=$scriptFullDir/$scriptName;
scriptParentDir=$(dirname "$scriptFullDir")
# -- /auto: path variables

# -- auto: common helper functions
printTitle()  { echo;echo; msg="${*}"; linesno=$(( ${#msg} + 4 )); msglines=$(for i in $(seq ${linesno});do echo -n "=";done);echo -e "${msglines}\n# ${msg} #\n${msglines}"; }
gitReposList() { find . -mindepth 2 -maxdepth 2 -name .git -exec dirname {} \; -follow | sort; }
toggle_git_dirs() {
  local from="$1"
  local to="$2"
  find "$scriptFullDir" -mindepth 2 -maxdepth 2 -name "$from" | while IFS= read -r entry; do
    mv "$entry" "${entry%/*}/$to"
  done
}
hidden_status() {
  local git_dirs
  local hidden_dirs
  git_dirs=$(find "$scriptFullDir" -mindepth 2 -maxdepth 2 -name ".git" | sort)
  hidden_dirs=$(find "$scriptFullDir" -mindepth 2 -maxdepth 2 -name ".git-hidden" | sort)
  local git_count=0
  local hidden_count=0
  [[ -n "$git_dirs" ]] && git_count=$(grep -c '^' <<< "$git_dirs")
  [[ -n "$hidden_dirs" ]] && hidden_count=$(grep -c '^' <<< "$hidden_dirs")

  [[ "true" = ${SILENT} ]] || echo "[${scriptBaseName}] .git: ${git_count} | .git-hidden: ${hidden_count}"
  if [[ "true" = ${VERBOSE} ]]; then
    [[ -n "$git_dirs" ]] && echo "$git_dirs"
    [[ -n "$hidden_dirs" ]] && echo "$hidden_dirs"
  fi
}
cleanup() {
  toggle_git_dirs ".git-hidden" ".git"
}
# -- /auto: common helper functions


# -- args parsing
# reset params
params=""
git_args=()
run_mode=false
hidden_action=""
# no params
[[ -z "${1}" ]] && NOARGS=true
# other params
while [[ -n "${1}" ]]
do
  if [[ "true" != "${run_mode}" ]] && [[ "${#git_args[@]}" -eq 0 ]]
  then
    case "${1}" in
      -f|--force)
        FORCE=true
      ;;
      -h|--help)
        HELP=true
      ;;
      -s|--silent)
        SILENT=true
      ;;
      -v|--verbose)
        VERBOSE=true
      ;;
      list-urls)
        run_mode=true
        params="git remote -v|grep 'fetch'|awk '{print \$2}'"
        SILENT=true
        break
      ;;
      update-all)
        run_mode=true
        params='git fetch -p && git checkout master && git pull;echo "--";'
        break
      ;;
      hidden-status|hidden-enable|hidden-disable)
        hidden_action="${1}"
        params="${1}"
        break
      ;;
      run)
        run_mode=true
      ;;
      *)
        git_args+=("$@")
        params+="$*"
        break
      ;;
    esac
  else
    params+="${1} "
  fi
  shift
done


# script usage
if [[ -z "${params}" ]] || [[ "true" = ${HELP} ]] || [[ "true" = ${NOARGS} ]];then
  printTitle "USAGE"
  echo "Use this script instead of raw 'git' whenever operating on the Meta-Repository root"
  echo "(so sub-repositories are tracked as regular files rather than gitlinks/submodules),"
  echo "or when executing batch commands across all sub-repositories at once."
  echo
  echo "[${scriptBaseName}] ${scriptName} [OPTIONS] <GIT-COMMAND> [GIT-ARGS]"
  echo "[${scriptBaseName}] ${scriptName} [OPTIONS] <CUSTOM-COMMAND> [ARGS]"
  printTitle "OPTIONS"
  echo "-f|--force        force update of repos list (do not use cache)"
  echo "-h|--help         print out this help"
  echo "-s|--silent       enable silent mode"
  echo "-v|--verbose      enable verbose output"
  printTitle "CUSTOM COMMANDS"
  echo "run <CMD> [ARGS]  execute command inside each existing (sub)repo"
  echo "list-urls         print list of remote-urls across (sub)repos"
  echo "update-all        fetch changes, switch back to master branch & pull across (sub)repos"
  echo "hidden-status     print current status of .git / .git-hidden across (sub)repos"
  echo "hidden-enable     hide .git directories (.git -> .git-hidden) across (sub)repos"
  echo "hidden-disable    restore .git directories (.git-hidden -> .git) across (sub)repos"
  echo
  exit 0
fi

# -- mode: hidden state management
if [[ -n "${hidden_action}" ]]
then
  case "${hidden_action}" in
    hidden-status)
      hidden_status
    ;;
    hidden-enable)
      toggle_git_dirs ".git" ".git-hidden"
      hidden_status
    ;;
    hidden-disable)
      toggle_git_dirs ".git-hidden" ".git"
      hidden_status
    ;;
  esac
  exit 0
fi

# -- mode: run command across sub-repositories
if [[ "true" = "${run_mode}" ]]
then
  # switch to scriptFullDir
  pushd "${scriptFullDir}" >/dev/null || exit 1

  # get available git repos (refresh if forced, missing, or older than 8 hours / 480 minutes)
  if [[ "true" = ${FORCE} ]] || [[ ! -f "${scriptFullDir}/.repos.list" ]] || [[ -n "$(find "${scriptFullDir}/.repos.list" -mmin +480 2>/dev/null)" ]]
  then
    [[ "true" = ${SILENT} ]] || echo "[${scriptBaseName}] fetching list of repositories"
    REPOS_LIST="$(gitReposList)"
    echo "${REPOS_LIST}" >"${scriptFullDir}/.repos.list"
  else
    [[ "true" = ${SILENT} ]] || echo "[${scriptBaseName}] reading list of repositories from cache"
    REPOS_LIST="$(cat "${scriptFullDir}/.repos.list")"
  fi

  # get skipped git repos (egrep pattern)
  if [[ -z "${REPOS_SKIP_PATTERN}" ]] && [[ -f "${scriptFullDir}/.repos.skip" ]]
  then
    REPOS_SKIP_PATTERN=$(cat "${scriptFullDir}/.repos.skip" | tr -d "\n")
  fi

  # set effective list of repos to work with
  repos=""
  for repo in ${REPOS_LIST}
  do
    if [[ ! -d "${repo}" ]]
    then
      [[ "true" = ${VERBOSE} ]] && echo "[${scriptName}] (!) missing repo: ${repo}"
      continue
    fi
    if [[ -n "${REPOS_SKIP_PATTERN}" ]] && grep -qE "${REPOS_SKIP_PATTERN}" <<< "${repo}"
    then
      [[ "true" = ${VERBOSE} ]] && echo "[${scriptName}] (-) repo: ${repo}"
    else
      [[ "true" = ${VERBOSE} ]] && echo "[${scriptName}] (+) repo: ${repo}"
      repos+="${repo} "
    fi
  done

  # run command(s) on all repos
  commands="${params}"
  if [[ "true" = ${VERBOSE} ]]
  then
    echo -e "\033[32m"
    printTitle "SUMMARY"
    echo "REPOS_LIST: ${REPOS_LIST}" | tr "\n" ":";echo
    echo "REPOS_SKIP_PATTERN: ${REPOS_SKIP_PATTERN}"
    echo "repos: ${repos}"
    echo "commands: ${commands}"
    echo -e "\033[0m"
  fi

  for repo in ${repos}
  do
    if [[ "true" = ${VERBOSE} ]] || [[ "true" != ${SILENT} ]];then
      printTitle "${repo}"
    fi
    cd "${repo}" >/dev/null || false
    eval ${commands}
    cd - >/dev/null || exit 1
  done
  popd >/dev/null 2>&1
  [[ "true" = ${SILENT} ]] || ( echo;echo; )
  exit 0
fi

# -- mode: atomic git wrapper in Meta-Repository root
set -euo pipefail
trap cleanup EXIT

cd "${scriptFullDir}"
toggle_git_dirs ".git" ".git-hidden"

git "${git_args[@]}"

# eof
