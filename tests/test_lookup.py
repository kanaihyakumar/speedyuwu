from speedy.cogs.lookup import valid_snowflake


def test_snowflake_validation_accepts_typical_discord_ids():
    assert valid_snowflake('1234567890123456789')
    assert valid_snowflake('12345678901234567')
    assert valid_snowflake('12345678901234567890')


def test_snowflake_validation_rejects_non_numeric_or_wrong_length_ids():
    for value in ('', '123', '1234567890123456', '123456789012345678901', 'not-an-id', '123 456789012345678'):
        assert not valid_snowflake(value)
