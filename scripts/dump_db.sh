#!/usr/bin/env bash

if [ -z "$DB_CONNECTION_STRING" ]; then
  echo "ERROR: DB_CONNECTION_STRING is not set"
  exit 1
fi

if [ -z "$DB_RO_CONNECTION_STRING" ]; then
  echo "ERROR: DB_RO_CONNECTION_STRING is not set"
  exit 1
fi

# params
DUMP_DIR="dump_$(date -u +%Y-%m-%dT%H_%M_%SZ)"
TIME_RANGE_FILTER="created_at >= date_trunc('week', now()) - interval '7 days' AND created_at < date_trunc('week', now())"
BUSINESS_IDS=("cb9842ed-e9ce-4fe1-acb8-a08f349cbdb2" "bee23620-a33e-4514-8c04-480916f4f5de" "1a8ec1ca-4a36-415a-a3aa-68e0b9914761")

# hh_core schema tables
mkdir -p $DUMP_DIR
eval $(echo "$DB_RO_CONNECTION_STRING" | sed -E 's|.*://([^:]+):([^@]+)@([^:]+):([^/]+)/(.+)| USERNAME=\1 PASSWD=\2 HOSTNAME=\3 PORT_NUMBER=\4 DB_NAME=\5|')
PGPASSWORD=$PASSWD pg_dump --host=$HOSTNAME --port=$PORT_NUMBER --username=$USERNAME --dbname=$DB_NAME --schema-only --no-owner --no-privileges \
    --table=hh_core.hh_work_order \
    --table=hh_core.hh_business \
    --table=hh_core.hh_location \
    --table=hh_core.hh_address \
    --table=hh_core.route_daily_sequence \
    > $DUMP_DIR/hh_core.schema.sql
for bid in "${BUSINESS_IDS[@]}"; do
    echo $bid
    mkdir -p $DUMP_DIR/$bid
    # note that some referential tables are not time bounded
    PGPASSWORD=$PASSWD psql -h $HOSTNAME -U $USERNAME -d $DB_NAME <<EOF
        SELECT set_config('app.current_business_id', '$bid', false);
        \COPY (SELECT * FROM hh_core.hh_business) TO '$DUMP_DIR/$bid/hh_business.csv' WITH CSV HEADER                
        \COPY (SELECT * FROM hh_core.hh_location) TO '$DUMP_DIR/$bid/hh_location.csv' WITH CSV HEADER
        \COPY (SELECT * FROM hh_core.hh_address) TO '$DUMP_DIR/$bid/hh_address.csv' WITH CSV HEADER        
        \COPY (SELECT * FROM hh_core.hh_work_order WHERE $TIME_RANGE_FILTER) TO '$DUMP_DIR/$bid/hh_work_order.csv' WITH CSV HEADER
        \COPY (SELECT * FROM hh_core.route_daily_sequence WHERE $TIME_RANGE_FILTER) TO '$DUMP_DIR/$bid/route_daily_sequence.csv' WITH CSV HEADER
EOF
    # anonymize out PII attributes
    python3 anonymize_attributes.py $DUMP_DIR/$bid/hh_business.csv "address,website,business_title,phone_number,business_hours,business_email,invoice_note"
    python3 anonymize_attributes.py $DUMP_DIR/$bid/hh_location.csv "location_name,created_by,last_modified_by"
    python3 anonymize_attributes.py $DUMP_DIR/$bid/hh_address.csv "line1,last_modified_by,created_by,unit_number,address_name,attention"
    python3 anonymize_attributes.py $DUMP_DIR/$bid/hh_work_order.csv "created_by,last_modified_by,driver_username"
    python3 anonymize_attributes.py $DUMP_DIR/$bid/route_daily_sequence.csv "created_by,last_modified_by"
done


# vision.video_artifacts table
eval $(echo "$DB_CONNECTION_STRING" | sed -E 's|.*://([^:]+):([^@]+)@([^:]+):([^/]+)/(.+)| USERNAME=\1 PASSWD=\2 HOSTNAME=\3 PORT_NUMBER=\4 DB_NAME=\5|')
PGPASSWORD=$PASSWD pg_dump --host=$HOSTNAME --port=$PORT_NUMBER --username=$USERNAME --dbname=$DB_NAME --schema-only --no-owner --no-privileges --table=vision.video_artifacts > $DUMP_DIR/vision.schema.sql
PGPASSWORD=$PASSWD psql -h $HOSTNAME -U $USERNAME -d $DB_NAME \
    -c "\COPY (SELECT * FROM vision.video_artifacts WHERE $TIME_RANGE_FILTER) TO '$DUMP_DIR/video_artifacts.csv' WITH CSV HEADER"