package expo.modules.opencuriaappruntime

import expo.modules.kotlin.services.FilePermissionService.Permission
import java.io.File
import java.io.IOException
import java.util.EnumSet

/**
 * The path rules of [AppFileAccess] over plain directories. A path counts by
 * its canonical form (links and `..` resolved), and the first group of roots
 * that contains it decides: the app's own data and cache are read-write, its
 * installed version is read-only, OpenCuria's storage (which holds those
 * directories, so they come first) is closed, shared storage follows the
 * file's own permissions, and everything else is closed.
 */
internal class AppPathPolicy(
  writable: List<File>,
  readable: List<File>,
  closed: List<File>,
  shared: List<File>
) {
  private val writable = writable.mapNotNull(::canonical)
  private val readable = readable.mapNotNull(::canonical)
  private val closed = closed.mapNotNull(::canonical)
  private val shared = shared.mapNotNull(::canonical)

  /** What the app may do with a file system path. */
  fun permissions(path: String): EnumSet<Permission> {
    val file = canonical(File(path)) ?: return EnumSet.noneOf(Permission::class.java)
    return when {
      writable.any(file::isWithin) -> EnumSet.of(Permission.READ, Permission.WRITE)
      readable.any(file::isWithin) -> EnumSet.of(Permission.READ)
      closed.any(file::isWithin) -> EnumSet.noneOf(Permission::class.java)
      shared.any(file::isWithin) -> EnumSet.noneOf(Permission::class.java).apply {
        val target = File(file)
        if (target.canRead()) add(Permission.READ)
        if (target.canWrite()) add(Permission.WRITE)
      }
      else -> EnumSet.noneOf(Permission::class.java)
    }
  }

  private companion object {
    fun canonical(file: File): String? = try {
      file.canonicalPath
    } catch (_: IOException) {
      null
    }
  }
}

private fun String.isWithin(root: String) = this == root || startsWith("$root/")
