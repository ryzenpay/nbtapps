// SPDX-License-Identifier: LicenseRef-PolyForm-Strict-1.0.0
// Required Notice: Copyright (c) 2026 Tom Pryor - NBTApps (https://github.com/tom-pryor/nbtapps)
package com.nbtapps.store.data.catalogue

import android.content.Context
import com.nbtapps.store.data.crypto.Hex
import dagger.hilt.android.qualifiers.ApplicationContext
import java.io.IOException
import java.io.InputStream
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * Serves a bundled snapshot of the official catalogue from the APK's assets (`assets/catalogue/bundled/`),
 * verified against the official index and package public keys ([OfficialCatalogue.INDEX_KEY] and
 * [OfficialCatalogue.PACKAGE_KEY]). Requires no internet connection.
 */
@Singleton
class BundledCatalogueSource @Inject constructor(
    @ApplicationContext private val context: Context,
) : CatalogueSource {

    override val keys = SourceKeys(
        index = requireNotNull(Hex.decodeOrNull(OfficialCatalogue.INDEX_KEY, 32)),
        packages = requireNotNull(Hex.decodeOrNull(OfficialCatalogue.PACKAGE_KEY, 32)),
    )

    override suspend fun fetch(path: String): ByteArray = withContext(Dispatchers.IO) {
        if (path.split('/').any { it.isEmpty() || it == "." || it == ".." }) {
            throw IOException("Invalid catalogue path: $path")
        }
        context.assets.open("$ASSET_ROOT/v1/$path").use { it.readBytes() }
    }

    override suspend fun openArchive(url: String): InputStream = withContext(Dispatchers.IO) {
        val name = url.substringAfterLast('/')
        if (name.isEmpty() || !name.endsWith(".nbtpkg") || name.startsWith(".")) {
            throw IOException("The bundled catalogue has no archive for $url")
        }
        context.assets.open("$ASSET_ROOT/archives/$name")
    }

    private companion object {
        private const val ASSET_ROOT = "catalogue/bundled"
    }
}
