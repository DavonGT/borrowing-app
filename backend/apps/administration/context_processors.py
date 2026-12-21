def web_session(request):
    return {"web_account": getattr(request, "web_account", None)}
