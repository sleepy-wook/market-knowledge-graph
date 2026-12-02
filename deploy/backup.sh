#!/bin/sh
# 매일 onto DB를 덤프하고 7일 지난 것은 지운다. (cron: 30 3 * * * /home/wook/wook-ontology/deploy/backup.sh)
# 같은 디스크에 남기므로 실수(잘못 지움 · 잘못 넣음)는 되돌리지만 디스크 고장은 못 막는다.
set -eu
DIR=/home/wook/backups/onto
mkdir -p "$DIR"
pg_dump -d onto -Fc -f "$DIR/onto-$(date +%F).dump"
find "$DIR" -name 'onto-*.dump' -mtime +7 -delete
