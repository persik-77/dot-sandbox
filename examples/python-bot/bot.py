"""A local command bot with no account or external service."""
def reply(message):
    command, _, value = message.strip().partition(" ")
    if command == "/double" and value.isdecimal() and len(value)<=9:
        return str(2 * int(value))
    return "Usage: /double NUMBER"


if __name__ == "__main__":
    print(reply(input("> ")))
