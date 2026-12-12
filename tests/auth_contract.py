def service_scopes(operation: dict) -> list[str]:
    return sorted(
        {
            item.split("(", 1)[1].split(",", 1)[0]
            for item in operation.get("x-accepts", [])
            if item.startswith("ServiceJWT(") and "/import-schedule," not in item
        }
    )
