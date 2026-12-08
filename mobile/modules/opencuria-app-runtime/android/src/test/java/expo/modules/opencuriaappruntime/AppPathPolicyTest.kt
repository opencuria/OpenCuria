package expo.modules.opencuriaappruntime

import expo.modules.kotlin.services.FilePermissionService.Permission
import java.io.File
import java.nio.file.Files
import java.util.EnumSet
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class AppPathPolicyTest {
  @get:Rule val folder = TemporaryFolder()

  private val none: EnumSet<Permission> = EnumSet.noneOf(Permission::class.java)
  private val read: EnumSet<Permission> = EnumSet.of(Permission.READ)
  private val readWrite: EnumSet<Permission> = EnumSet.of(Permission.READ, Permission.WRITE)

  /** OpenCuria's storage holding one app's directories, plus shared storage. */
  private inner class Layout {
    val root: File = folder.root
    val openCuria = dir("opencuria")
    val app = dir("opencuria/apps/app-1")
    val data = dir("opencuria/apps/app-1/data")
    val cache = dir("opencuria/apps/app-1/cache")
    val install = dir("opencuria/apps/app-1/versions/v1")
    val shared = dir("storage")
    val policy = AppPathPolicy(
      writable = listOf(data, cache),
      readable = listOf(install),
      closed = listOf(openCuria),
      shared = listOf(shared)
    )

    fun dir(path: String): File = File(root, path).apply { mkdirs() }

    fun file(path: String): File = File(root, path).apply {
      parentFile?.mkdirs()
      writeText("x")
    }

    fun permissions(file: File): EnumSet<Permission> = policy.permissions(file.path)
  }

  @Test
  fun theAppReadsAndWritesItsDataAndCacheInsideOpenCuriasStorage() {
    val layout = Layout()
    assertEquals(readWrite, layout.permissions(layout.data))
    assertEquals(readWrite, layout.permissions(layout.file("opencuria/apps/app-1/data/notes.json")))
    assertEquals(readWrite, layout.permissions(File(layout.cache, "new/file.png")))
  }

  @Test
  fun theAppOnlyReadsItsInstalledVersion() {
    val layout = Layout()
    assertEquals(read, layout.permissions(layout.install))
    assertEquals(read, layout.permissions(layout.file("opencuria/apps/app-1/versions/v1/bundle.js")))
  }

  @Test
  fun everythingElseOfOpenCuriaIsClosed() {
    val layout = Layout()
    assertEquals(none, layout.permissions(layout.openCuria))
    assertEquals(none, layout.permissions(layout.app))
    assertEquals(none, layout.permissions(layout.file("opencuria/shared_prefs/session.xml")))
    assertEquals(none, layout.permissions(layout.file("opencuria/apps/app-2/data/secret.json")))
    // Another installed version of the same app is not the one that runs.
    assertEquals(none, layout.permissions(layout.file("opencuria/apps/app-1/versions/v0/bundle.js")))
  }

  @Test
  fun aRootIsNoPrefixOfItsSiblings() {
    val layout = Layout()
    assertEquals(none, layout.permissions(layout.file("opencuria/apps/app-1/data-old/secret.json")))
    assertEquals(none, layout.permissions(layout.file("opencuria/apps/app-1/cache2/secret.json")))
    assertEquals(none, layout.permissions(layout.file("opencuria/apps/app-1/versions/v10/bundle.js")))
  }

  @Test
  fun dotsAndLinksCountWhereTheyLead() {
    val layout = Layout()
    val secret = layout.file("opencuria/shared_prefs/session.xml")
    assertEquals(none, layout.policy.permissions("${layout.data.path}/../../app-2/data"))
    assertEquals(none, layout.policy.permissions("${layout.data.path}/../../../shared_prefs/session.xml"))
    val link = File(layout.data, "session.xml")
    Files.createSymbolicLink(link.toPath(), secret.toPath())
    assertEquals(none, layout.permissions(link))
    // A link into the app's own data is the data.
    val own = layout.file("opencuria/apps/app-1/data/own.json")
    val shortcut = File(layout.shared, "own.json")
    Files.createSymbolicLink(shortcut.toPath(), own.toPath())
    assertEquals(readWrite, layout.permissions(shortcut))
  }

  @Test
  fun sharedStorageFollowsTheFilesOwnPermissions() {
    val layout = Layout()
    val photo = layout.file("storage/emulated/0/DCIM/photo.jpg")
    assertEquals(readWrite, layout.permissions(photo))
    photo.setWritable(false, false)
    val expected = if (photo.canWrite()) readWrite else read
    assertEquals(expected, layout.permissions(photo))
    assertEquals(none, layout.permissions(File(layout.shared, "emulated/0/missing.jpg")))
  }

  @Test
  fun pathsOutsideEveryRootAreClosed() {
    val layout = Layout()
    assertEquals(none, layout.permissions(layout.file("elsewhere/passwd")))
    assertEquals(none, layout.policy.permissions(layout.root.path))
    assertEquals(none, layout.policy.permissions("/proc/self/environ"))
  }
}
