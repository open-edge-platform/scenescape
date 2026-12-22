#!/bin/sh

# SPDX-FileCopyrightText: (C) 2021 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

. tools/yaml_parse.sh

set -e

# Print $1 single-quoted so it is safe to embed in a POSIX shell command line
shell_quote() {
    printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

if command -v apt-get > /dev/null ; then
    PKG_MANAGER="apt-get"
elif command -v dnf > /dev/null ; then
    PKG_MANAGER="dnf"
else
    echo "This script will only work on a Debian/Ubuntu or Fedora/RHEL based system."
    echo "Cannot proceed."
    exit 1
fi

if ! command -v sudo > /dev/null ; then
    echo Please install sudo.
    echo Cannot proceed.
    exit 1
fi

CUID=$(id -u)
if [ $CUID -lt 1000 ] ; then
    echo Cannot run as system user.
    exit 1
fi
OWNER=$(stat -c '%u' .)
if [ $CUID -ne $OWNER ] ; then
    echo Directory owner is not the same as current user.
    echo Cannot proceed.
    exit 1
fi

if grep -E '\^M\$?$' scene_common/src/scene_common/scenescape.py >/dev/null ; then
    echo Line endings have been mangled.
    echo Cannot proceed.
    exit 1
fi

PACKAGES=""
if [ "$PKG_MANAGER" = "apt-get" ] ; then
    for cmd in git curl make openssl unzip ; do
        if ! dpkg -s ${cmd} > /dev/null ; then
            PACKAGES="${PACKAGES} ${cmd}"
        fi
    done
    if [ -n "${PACKAGES}" ] ; then
        echo Running sudo to install needed packages: ${PACKAGES}
        sudo apt-get update
        sudo apt-get install -y ${PACKAGES}
    fi
elif [ "$PKG_MANAGER" = "dnf" ] ; then
    for cmd in git curl make openssl unzip nmap-ncat ; do
        if ! rpm -q ${cmd} > /dev/null ; then
            PACKAGES="${PACKAGES} ${cmd}"
        fi
    done
    if [ -n "${PACKAGES}" ] ; then
        echo Running sudo to install needed packages: ${PACKAGES}
        sudo dnf update
        sudo dnf install -y ${PACKAGES}
    fi
fi

#Define port numbers
BROKER_PORT=${BROKER_PORT:-1883}
HTTPS_PORT=${HTTPS_PORT:-443}

if command nc -z 127.0.0.1 $BROKER_PORT ; then
    echo "Port $BROKER_PORT is already in use."
    while true ; do
        printf '%s' "Please enter an alternative port for MQTT broker (default was $BROKER_PORT): "
        read -r new_port
        if [ -z "$new_port" ] ; then
            echo "Port cannot be empty. Please try again."
            continue
        fi
        if command nc -z 127.0.0.1 $new_port ; then
            echo "Port $new_port is also in use. Please try a different port."
            continue
        fi
        BROKER_PORT=$new_port
        break
    done
fi

if command nc -z 127.0.0.1 $HTTPS_PORT ; then
    echo "Port $HTTPS_PORT is already in use."
    while true ; do
        printf '%s' "Please enter an alternative port for HTTPS (default was $HTTPS_PORT): "
        read -r new_port
        if [ -z "$new_port" ] ; then
            echo "Port cannot be empty. Please try again."
            continue
        fi
        if command nc -z 127.0.0.1 $new_port ; then
            echo "Port $new_port is also in use. Please try a different port."
            continue
        fi
        HTTPS_PORT=$new_port
        break
    done
fi

export BROKER_PORT
export HTTPS_PORT

version_check()
{
    printf '%s\n%s\n' "$2" "$1" | sort --check=quiet --version-sort
}

if ! (docker compose version 2>/dev/null | grep "Docker Compose version" > /dev/null); then
    # Only install Docker if Ubuntu/Debian based system is used - Fedora/RHEL based systems have docker-compose in their repos already
    if [ "$PKG_MANAGER" = "apt-get" ]; then
        echo '########################################'
        echo Installing docker
        echo '########################################'
        sh tools/get_docker.sh
    fi
else
    DOCKER_MINIMUM=20.10.23
    DOCKER_VERSION=$(docker --version | sed -E -e 's/.* ([0-9]+[.][0-9]+[.][0-9]+)([-+][0-9a-zA-Z]+)?[, ].*/\1/')
    if ! version_check ${DOCKER_VERSION} ${DOCKER_MINIMUM} ; then
        echo Docker version ${DOCKER_VERSION} is too old, need ${DOCKER_MINIMUM} or higher
        exit 1
    fi
    COMPOSE_MINIMUM=2.24.2
    COMPOSE_VERSION=$(docker compose version | sed -E -e 's/.*v([0-9]+[.][0-9]+[.][0-9]+)(-[0-9a-zA-Z]+)?.*/\1/')
    if ! version_check ${COMPOSE_VERSION} ${COMPOSE_MINIMUM} ; then
        echo Docker Compose plugin version ${COMPOSE_VERSION} is too old, need ${COMPOSE_MINIMUM} or higher
        exit 1
    fi
fi

if [ "${SKIPYML}" != "1" ] ; then
    if [ "${KUBERNETES}" != "1" ] && [ -e docker-compose.yml ] ; then
        while true ; do
            printf '%s' "docker-compose.yml already exists. Replace it with docker compose example file? "
            read -r yn
            case $yn in
                [Yy]*)
                    break
                    ;;
                [Nn]*)
                    if ! tools/yaml_validator docker-compose.yml ; then
                        echo "docker-compose.yml is not valid"
                        exit 1
                    fi
                    SKIPYML=1
                    break
                    ;;
                *)
                    echo "Please answer yes or no."
                    ;;
            esac
        done
    fi

    if [ "${SKIPYML}" != "1" ] ; then
        rm -f docker-compose.yml
        make docker-compose.yml
    fi
fi

COMPOSE=docker-compose.yml
COMPOSE_services=$(parse_yaml ${COMPOSE} COMPOSE_ | grep COMPOSE_services | sed -E -e 's/COMPOSE_services_([^_+]+)[+_]?.*/\1/'|sort -u)

DIRNAME=$(basename ${PWD})
for s in ${COMPOSE_services}
do
    SVC="${DIRNAME}_${s}_1"
    if [ -n "$(docker ps -q -f name=^/${SVC}$)" ] ; then
        echo "Service $s already running. Please terminate all Scenescape services."
        exit 1
    fi
done

SUPASS=$(openssl rand -base64 48 | tr -dc 'A-Za-z0-9!@#$%^&*()_+-=[]{}|;:,.<>?/~' | head -c 24)
PGPASS=$(openssl rand -base64 48 | tr -dc 'A-Za-z0-9!@#$%^&*()_+-=[]{}|;:,.<>?/~' | head -c 16)

if ! groups | grep docker > /dev/null ; then
    sudo usermod -a -G docker ${USER}
    echo
    echo Please enter the password for $USER to continue building
    # Single-quote every value so shell metacharacters in the generated
    # passwords (or PWD) cannot break or alter the command run by su.
    inner_cmd="cd $(shell_quote "${PWD}") && ./$(shell_quote "$0")"
    exec su - "${USER}" -c "env SKIPYML=1 SUPASS=$(shell_quote "${SUPASS}") DBPASS=$(shell_quote "${DBPASS}") CERTPASS=$(shell_quote "${CERTPASS}") ${SHELL} -c $(shell_quote "${inner_cmd}")"
fi

echo '########################################'
echo Building Scenescape
echo '########################################'

make -C docs clean

if [ "${KUBERNETES}" = "1" ] ; then
    make init-secrets build-core-images CERTPASS="${CERTPASS}" DBPASS="${DBPASS}"
else
    make CERTPASS="${CERTPASS}" DBPASS="${DBPASS}"
fi

if manager/tools/upgrade-database --check ; then
    UPGRADEDB=0
    echo "No upgrade needed"

else
    while true ; do
        echo
        echo
        printf '%s' "Your database needs to be upgraded. Backup and upgrade now? "
        read -r yn
        case $yn in
            [Yy]*)
                UPGRADEDB=1
                break
                ;;
            [Nn]*)
                break
                ;;
            *)
                echo "Please answer yes or no."
                ;;
        esac
    done

    if [ "${UPGRADEDB}" != "1" ] ; then
        echo
        echo "ABORTING"
        echo "Database must be upgraded in order to continue"
        exit 1
    fi

    UPGRADE_LOG=/tmp/upgrade.$$.log
    manager/tools/upgrade-database 2>&1 | tee ${UPGRADE_LOG}
    NEW_DB=$(grep -E 'Upgraded database .* has been created' ${UPGRADE_LOG} | awk '{print $NF}')
    if [ ! -d "${NEW_DB}/db" ] || [ ! -d "${NEW_DB}/migrations" ] ; then
        echo
        echo "ABORTING"
        echo "Automatic upgrade of database failed"
        exit 1
    fi

    rsync -a --delete ${NEW_DB}/db ${NEW_DB}/migrations .
fi

if [ "${SKIP_BRINGUP}" != "1" ] ; then
    if [ "${KUBERNETES}" = "1" ] ; then
        echo "Using Kubernetes deployment"
        DEPLOYMENT_TEST=${DEPLOYMENT_TEST:-0}
        make demo-k8s SUPASS=$SUPASS PGPASS=$PGPASS DEPLOYMENT_TEST=$DEPLOYMENT_TEST
    else
        echo "Using Docker Compose deployment"
        make demo SUPASS=$SUPASS
    fi
    echo
    echo "====================================================================="
    echo "The autogenerated Scenescape superuser password (SUPASS) is:"
    echo
    echo "    $SUPASS"
    echo
    echo "Please copy this password to use in your browser when prompted."
    echo "====================================================================="
fi
