#!/bin/sh
# Nightly backup of the database and photos. Keeps 30 days.
set -e
cd /opt/commongood
mkdir -p backups
STAMP=$(date +%Y%m%d)
sqlite3 data/commongood.db ".backup backups/commongood-$STAMP.db"
tar czf backups/uploads-$STAMP.tgz -C data uploads
find backups -type f -mtime +30 -delete
