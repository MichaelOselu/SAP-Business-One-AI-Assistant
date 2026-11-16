from fastapi import Request


def get_sap_client(request: Request):
    return request.app.state.sap_client
