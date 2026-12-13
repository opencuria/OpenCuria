import pytest

from repo_rules.kotlin import plain_kotlin

PLAIN = "package expo.modules.push\n\nimport java.util.Base64\n\nclass Decryptor\n"


@pytest.mark.parametrize(
    "text",
    [
        PLAIN + "import android.content.Context\n",
        "package x\nimport androidx.core.graphics.Insets\n",
        "package x\nimport expo.modules.kotlin.modules.Module\n",
        "package x\nimport com.facebook.react.bridge.ReadableMap\n",
        "package x\nobject Bridge {\n  external fun start(): Long\n}\n",
    ],
)
def test_platform_and_jni_code_is_no_plain_kotlin(text):
    assert not plain_kotlin("a/Bridge.kt", text)


def test_a_class_of_the_jvm_alone_is_plain_kotlin():
    assert plain_kotlin("a/Decryptor.kt", PLAIN)
    assert not plain_kotlin("a/Decryptor.java", PLAIN)
