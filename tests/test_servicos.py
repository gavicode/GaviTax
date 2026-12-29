"""API HTTP local e atualização das tabelas."""

import io
import json
import os
import re
import threading
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from auditor_ibs_cbs import atualizacao, carregar, cli, leitor, servidor
from auditor_ibs_cbs.servidor import criar_handler

RAIZ = Path(__file__).resolve().parent.parent
EXEMPLOS = RAIZ / "exemplos"
DADOS = RAIZ / "src" / "auditor_ibs_cbs" / "dados"


@pytest.fixture(scope="module")
def api():
    servidor = ThreadingHTTPServer(("127.0.0.1", 0), criar_handler(carregar()))
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{servidor.server_address[1]}"
    servidor.shutdown()


def _get(url):
    with urllib.request.urlopen(url) as r:
        return json.load(r)


def _post(url, dados):
    with urllib.request.urlopen(urllib.request.Request(url, data=dados, method="POST")) as r:
        return json.load(r)


def test_saude(api):
    d = _get(api + "/saude")
    assert d["ok"] and d["tabelas"]["licenca"] == "MIT"


def test_auditar_xml_e_zip(api):
    d = _post(api + "/auditar", (EXEMPLOS / "07-valores-errados.xml").read_bytes())
    assert {a["rejeicao"] for a in d["documentos"][0]["achados"]} == {"1069", "1150", "1076"}
    z = _post(api + "/auditar", (EXEMPLOS / "lote-exemplo.zip").read_bytes())
    assert z["resumo"]["notas"] == 3


def test_zip_e_auditado_um_xml_por_vez(api, monkeypatch):
    abertos = []

    def percorrer(_fonte, _nome):
        for n in range(3):
            assert len(auditados) == n  # o anterior já foi auditado antes de abrir o próximo
            abertos.append(n)
            yield f"lote.zip!{n}.xml", b"<a/>"

    auditados = []
    original = servidor._auditar
    monkeypatch.setattr(servidor, "percorrer_zip", percorrer)
    monkeypatch.setattr(servidor, "_auditar", lambda *a: auditados.append(a[0]) or original(*a))
    r = _post(api + "/auditar", (EXEMPLOS / "lote-exemplo.zip").read_bytes())
    assert len(r["documentos"]) == len(abertos) == 3


def test_zip_com_um_arquivo_estragado_nao_derruba_o_lote(api):
    correta = (EXEMPLOS / "01-correta.xml").read_bytes()
    pacote = io.BytesIO()
    with zipfile.ZipFile(pacote, "w", zipfile.ZIP_STORED) as z:
        z.writestr("a.xml", correta)
        z.writestr("b.xml", b"<conteudo-que-sera-estragado/>")
        z.writestr("c.xml", b'<?xml version="1.0" encoding="UTF-7"?><a/>')
        z.writestr("d.xml", correta)
    dados = pacote.getvalue().replace(b"<conteudo-que-sera-estragado/>", b"<conteudo-que-foi-estragado!!/")
    r = _post(api + "/auditar", dados)
    assert [d["origem"] for d in r["documentos"]] == ["a.xml", "b.xml", "c.xml", "d.xml"]
    assert [d["achados"][0]["codigo"] for d in r["documentos"][1:3]] == ["AIC-001", "AIC-001"]


def test_zip_estragado_byte_a_byte_sempre_responde(api):
    pacote = io.BytesIO()
    with zipfile.ZipFile(pacote, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("ção.xml", b"<a/>")
        z.writestr("b.xml", b"<b/>")
    bom = pacote.getvalue()
    for i in range(2, len(bom)):  # os dois primeiros bytes dizem que é .zip
        for valor in (0x00, 0xFF):
            ruim = bom[:i] + bytes([valor]) + bom[i + 1 :]
            assert all(d["achados"][0]["codigo"] == "AIC-001" for d in _post(api + "/auditar", ruim)["documentos"])


@pytest.mark.parametrize("ruim", ["<mod>5\u00b2</mod>", "<mod>\u0665\u0665</mod>", "FUNDO"])
def test_documento_estranho_nao_derruba_o_lote(api, tmp_path, capsys, ruim):
    correta = (EXEMPLOS / "01-correta.xml").read_text(encoding="utf-8")
    if ruim == "FUNDO":
        estranha = correta.replace("</IBSCBS>", "<gTransfCred>" + "<a>" * 5000 + "</a>" * 5000 + "</gTransfCred></IBSCBS>", 1)
    else:
        estranha = correta.replace("<mod>55</mod>", ruim, 1)
    assert estranha != correta
    pacote = io.BytesIO()
    with zipfile.ZipFile(pacote, "w") as z:
        z.writestr("a.xml", estranha)
        z.writestr("b.xml", correta)
    assert [d["origem"] for d in _post(api + "/auditar", pacote.getvalue())["documentos"]] == ["a.xml", "b.xml"]
    (tmp_path / "lote.zip").write_bytes(pacote.getvalue())
    assert cli.main(["auditar", str(tmp_path / "lote.zip"), "-f", "json"]) in (0, 1)
    assert "b.xml" in capsys.readouterr().out


def test_zip64_com_deslocamento_impossivel_nao_derruba_o_lote(api):
    pacote = io.BytesIO()
    with zipfile.ZipFile(pacote, "w") as z:
        z.writestr("a.xml", b"<a/>")
        z.writestr("b.xml", b"<b/>")
        z.filelist[1].header_offset = 0xFF << 56 >> 1
    assert _post(api + "/auditar", pacote.getvalue())["documentos"]


@pytest.mark.parametrize("formato", ["texto", "json", "csv", "md", "resumo-csv", "html"])
def test_relatorio_sai_mesmo_com_valor_absurdo_nome_estranho_e_pasta_fechada(tmp_path, monkeypatch, formato):
    correta = (EXEMPLOS / "28-cte-correto.xml").read_text(encoding="utf-8")
    absurda = re.sub(r"<vBC>[^<]*</vBC>", "<vBC>" + "9" * 1_000_001 + "</vBC>", correta)
    assert absurda != correta
    (tmp_path / "a.xml").write_text(absurda, encoding="utf-8")
    try:
        Path(os.fsdecode(os.fsencode(tmp_path) + b"/nota\xe7.xml")).write_text(correta, encoding="utf-8")
    except (OSError, UnicodeError):  # Windows e macOS não aceitam esse nome
        (tmp_path / "nota.xml").write_text(correta, encoding="utf-8")
    andar = os.walk

    def com_pasta_fechada(topo, onerror=None):
        yield from andar(topo, onerror=onerror)
        onerror(PermissionError(13, "Permission denied", str(tmp_path / "fechada")))

    monkeypatch.setattr(leitor.os, "walk", com_pasta_fechada)
    saida = tmp_path / "relatorio.txt"
    assert cli.main(["auditar", str(tmp_path), "-f", formato, "-o", str(saida)]) == 0
    assert saida.read_text(encoding="utf-8")
    assert [o for o, _ in leitor.percorrer([tmp_path])][-1].endswith("fechada")


def test_atalho_quebrado_na_pasta_e_ignorado_e_pedido_direto_vira_aviso(tmp_path):
    try:
        (tmp_path / "quebrado.xml").symlink_to(tmp_path / "nao-existe.xml")
    except OSError:
        pytest.skip("este sistema não deixa criar atalhos")
    assert list(leitor.percorrer([tmp_path])) == []
    [(_, erro)] = leitor.percorrer([tmp_path / "quebrado.xml"])
    assert isinstance(erro, OSError)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="só existe em Linux e macOS")
def test_fila_na_pasta_nao_trava_o_lote(tmp_path):
    os.mkfifo(tmp_path / "a.zip")
    (tmp_path / "b.xml").write_text("<a/>", encoding="utf-8")
    assert [o for o, _ in leitor.percorrer([tmp_path])] == [str(tmp_path / "b.xml")]
    [(_, erro)] = leitor.percorrer([tmp_path / "a.zip"])
    assert isinstance(erro, OSError)


def test_pasta_que_lista_mas_nao_abre_nao_para_o_lote(tmp_path, monkeypatch):
    correta = tmp_path / "b.xml"
    correta.write_text("<a/>", encoding="utf-8")
    (tmp_path / "a.xml").write_text("<a/>", encoding="utf-8")
    real = os.stat

    def stat(caminho, *a, **k):
        if str(caminho).endswith("a.xml"):
            raise PermissionError(13, "Permission denied", str(caminho))
        return real(caminho, *a, **k)

    monkeypatch.setattr(os, "stat", stat)
    assert [o for o, c in leitor.percorrer([tmp_path]) if isinstance(c, bytes)] == [str(correta)]


def test_consultar(api):
    assert "200003" in _get(api + "/consultar/10063021")["cclasstrib_com_lista"]
    assert _get(api + "/consultar/200003")["cst"] == "200"


def test_rotas_invalidas(api):
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(api + "/nada")
    assert e.value.code == 404
    with pytest.raises(urllib.error.HTTPError) as e:
        _post(api + "/auditar", b"")
    assert e.value.code == 413


def test_atualizar_de_fonte_local(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDITOR_IBS_CBS_DADOS", str(tmp_path / "cache"))
    fonte = tmp_path / "fonte"
    fonte.mkdir()
    tabelas = json.loads((DADOS / "tabelas-rtc.json").read_text(encoding="utf-8"))
    tabelas["fonte"]["versao_base"] = "V9999"
    (fonte / "tabelas-rtc.json").write_text(json.dumps(tabelas), encoding="utf-8")
    (fonte / "ncm.json").write_text((DADOS / "ncm.json").read_text(encoding="utf-8"), encoding="utf-8")
    nova = atualizacao.baixar(fonte.as_uri() + "/")
    assert nova["versao_base"] == "V9999"
    carregar.cache_clear()
    try:
        assert carregar().fonte["versao_base"] == "V9999"  # a cópia mais nova passa a ser usada
    finally:
        carregar.cache_clear()


def test_atualizar_recusa_fonte_desconhecida(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDITOR_IBS_CBS_DADOS", str(tmp_path / "cache"))
    fonte = tmp_path / "fonte"
    fonte.mkdir()
    tabelas = json.loads((DADOS / "tabelas-rtc.json").read_text(encoding="utf-8"))
    tabelas["fonte"]["url"] = "https://exemplo.invalido/tabelas"
    (fonte / "tabelas-rtc.json").write_text(json.dumps(tabelas), encoding="utf-8")
    (fonte / "ncm.json").write_text((DADOS / "ncm.json").read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(ValueError):
        atualizacao.baixar(fonte.as_uri() + "/")
    assert not (tmp_path / "cache").exists()  # nada é gravado se a validação falhar
