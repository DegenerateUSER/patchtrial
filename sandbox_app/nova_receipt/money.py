from decimal import Decimal


def dollars(cents):
    return Decimal(cents) // 100
