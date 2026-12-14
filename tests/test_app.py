from src.app import saludar


def test_saludar():
    assert saludar("Python") == "Hola, Python!"
