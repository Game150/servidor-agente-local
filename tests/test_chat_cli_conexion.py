import io
from unittest.mock import patch

import httpx
import pytest
from rich.console import Console
from rich.prompt import Prompt

import chat_cli


@pytest.mark.parametrize("estado", [301, 302, 308])
@pytest.mark.parametrize("destino", ["https://ejemplo.test/api", None])
@pytest.mark.parametrize("stream", [False, True])
def test_redireccion_se_reporta_en_json_y_stream(estado, destino, stream):
    headers = {"Location": destino} if destino else {}
    transport = httpx.MockTransport(lambda solicitud: httpx.Response(estado, headers=headers))
    with chat_cli.ClienteAPI("http://ejemplo.test", transport=transport) as cliente:
        with pytest.raises(chat_cli.ErrorCLI) as error:
            if stream:
                cliente.completar_stream({"model": "uno"}, lambda texto: None)
            else:
                cliente.obtener_json("/v1/models")
    mensaje = str(error.value)
    assert str(estado) in mensaje and "redirige" in mensaje
    assert (destino or "sin indicar Location") in mensaje
    if destino:
        assert "Usa esa URL" in mensaje


def test_prompt_de_clave_oculta_entrada_y_no_muestra_default_vacio():
    salida = io.StringIO()
    consola = Console(file=salida)
    with patch.object(consola, "input", return_value="clave") as entrada:
        clave = Prompt.ask(
            "API key (Enter cancela)", password=True, default="",
            show_default=False, console=consola,
        )
    assert clave == "clave"
    assert entrada.call_args.kwargs["password"] is True
    assert "()" not in str(entrada.call_args.args[0])


def test_aplicacion_configura_prompt_de_api_key_seguro():
    with patch("chat_cli.ClienteAPI") as cliente, patch(
        "chat_cli.Prompt.ask", return_value="",
    ) as preguntar:
        cliente.return_value.__enter__.side_effect = chat_cli.ErrorAutenticacion("No autorizado")
        assert chat_cli.main(["--server", "http://localhost"]) == 1
    assert preguntar.call_args.kwargs["password"] is True
    assert preguntar.call_args.kwargs["show_default"] is False
