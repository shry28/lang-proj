def get_nested_city(user: dict) -> str:
    return user["address"]["city"]
