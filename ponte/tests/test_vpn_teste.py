"""Pacote de teste VPN só no robô (sem produção).

Trava as invariantes do desenho aprovado em 2026-12-26:
- só o tiksocket compartilha a rede da VPN (network_mode service:vpn),
  sem rede/portas próprias — sem outra porta de saída;
- killswitch ligado (FIREWALL on) e só a sub-rede interna liberada;
- ponte fora da VPN, falando com o robô por dentro (vpn:8787);
- volumes de teste separados, comentários e automática desligados;
- vigia sem aba presente no código (watchdog_loop ligado na subida).
"""
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


class TestVpnTeste(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compose = _read("docker-compose.vpn-teste.yml")

    def test_robo_so_na_rede_da_vpn(self):
        self.assertIn('network_mode: "service:vpn"', self.compose)
        # O bloco do tiksocket não pode ganhar rede nem porta própria.
        bloco = self.compose.split("\n  tiksocket:")[1].split("\n  ponte:")[0]
        self.assertNotIn("networks:", bloco)
        self.assertNotIn("ports:", bloco)

    def test_trava_anti_vazamento(self):
        self.assertIn('FIREWALL: "on"', self.compose)
        self.assertIn("FIREWALL_OUTBOUND_SUBNETS: 172.31.77.0/24",
                      self.compose)
        self.assertIn('FIREWALL_INPUT_PORTS: "8787"', self.compose)

    def test_vpn_brasil_ip_fixo_obrigatoria(self):
        # Sem endpoint/chaves a stack de teste nem sobe (fail-closed).
        for var in ("VPN_WG_ENDPOINT_IP", "VPN_WG_PUBLIC_KEY",
                    "VPN_WG_PRIVATE_KEY", "VPN_WG_ADDRESSES"):
            self.assertIn("${%s:?" % var, self.compose)

    def test_ponte_fora_da_vpn_e_teste_isolado(self):
        self.assertIn("TIKSOCKET_URL: http://vpn:8787", self.compose)
        self.assertIn("vpn-teste-tiktok-data", self.compose)
        self.assertIn("vpn-teste-ponte-data", self.compose)
        self.assertIn('COMMENTS_ENABLED: "false"', self.compose)
        self.assertIn('AUTO_MESSAGE_ENABLED: "false"', self.compose)
        self.assertIn('"127.0.0.1:8080:8080"', self.compose)

    def test_vigia_sem_aba_junto(self):
        service = _read("ponte", "app", "service.py")
        main = _read("ponte", "app", "__main__.py")
        self.assertIn("def watchdog_loop", service)
        self.assertIn("service.watchdog_loop", main)


if __name__ == "__main__":
    unittest.main()
