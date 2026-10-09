CREATE INDEX IF NOT EXISTS messages_type_time_ix
    ON messages(message_type, created_at_ms, message_order_key);

CREATE INDEX IF NOT EXISTS channels_parent_ix
    ON channels(parent_container_id, channel_id);
