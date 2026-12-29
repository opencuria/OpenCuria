package expo.modules.opencuriaappruntime

import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketException
import kotlin.concurrent.thread
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Test

class AppGatewayTest {
  /** A server that notes each request's path and token and answers with [redirects]. */
  private class Server(private val redirects: Map<String, () -> String> = emptyMap()) {
    val seen = mutableListOf<Pair<String, String?>>()
    private val socket = ServerSocket(0, 0, InetAddress.getLoopbackAddress())
    val url = "http://127.0.0.1:${socket.localPort}"

    init {
      thread {
        while (true) {
          try {
            socket.accept().use(::answer)
          } catch (_: SocketException) {
            break // Closed by [stop].
          }
        }
      }
    }

    private fun answer(connection: Socket) {
      val lines = connection.getInputStream().bufferedReader().lineSequence()
        .takeWhile(String::isNotEmpty).toList()
      val path = lines.first().split(" ")[1]
      val token = lines.firstOrNull { it.startsWith("X-OpenCuria-App-Session: ") }
      seen += path to token?.substringAfter(": ")
      val status = redirects[path]?.let { "302 Found\r\nLocation: ${it()}" } ?: "200 OK"
      connection.getOutputStream().write(
        "HTTP/1.1 $status\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".toByteArray()
      )
    }

    fun stop() = socket.close()
  }

  private val elsewhere = Server()
  private val gateway = Server(
    mapOf(
      "/gateway/api/80/download" to { "${elsewhere.url}/file" },
      "/gateway/api/80/old" to { "/gateway/api/80/new" }
    )
  )
  private val session =
    AppGateway.Session("${gateway.url}/gateway".toHttpUrl(), "token-1", "opencuria.local")
  private val client = AppGateway.routed(OkHttpClient.Builder()).build()

  @After
  fun stop() {
    AppGateway.close(session)
    gateway.stop()
    elsewhere.stop()
  }

  private fun get(url: String) {
    AppGateway.open(session)
    client.newCall(Request.Builder().url(url).build()).execute().close()
  }

  @Test
  fun `a redirect to another server leaves the token behind`() {
    get("http://api.opencuria.local/download")
    assertEquals(listOf("/gateway/api/80/download" to "token-1"), gateway.seen)
    assertEquals(listOf<Pair<String, String?>>("/file" to null), elsewhere.seen)
  }

  @Test
  fun `a redirect within the gateway keeps the token`() {
    get("http://api.opencuria.local/old")
    assertEquals(
      listOf("/gateway/api/80/old" to "token-1", "/gateway/api/80/new" to "token-1"),
      gateway.seen
    )
  }

  @Test
  fun `other hosts never see the token`() {
    get("${elsewhere.url}/plain")
    assertEquals(listOf<Pair<String, String?>>("/plain" to null), elsewhere.seen)
  }
}
