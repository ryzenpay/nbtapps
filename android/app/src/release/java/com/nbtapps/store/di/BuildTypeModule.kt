// SPDX-License-Identifier: LicenseRef-PolyForm-Strict-1.0.0
// Required Notice: Copyright (c) 2026 Tom Pryor - NBTApps (https://github.com/tom-pryor/nbtapps)
package com.nbtapps.store.di

import com.nbtapps.store.data.catalogue.BundledCatalogueSource
import com.nbtapps.store.data.catalogue.CatalogueSource
import com.nbtapps.store.data.link.BluetoothSerialLinkConnector
import com.nbtapps.store.data.link.LinkConnector
import dagger.Module
import dagger.Provides
import dagger.hilt.InstallIn
import dagger.hilt.components.SingletonComponent
import javax.inject.Singleton

/**
 * The release build serves a bundled snapshot of the official catalogue from APK assets, checked against the
 * official Ed25519 keys.
 *
 * Its one link to a head unit is Bluetooth serial, which the phone's pairing with the car encrypts and on which
 * the agent asks for `auth`. The debug build's plain TCP link is not in this build.
 */
@Module
@InstallIn(SingletonComponent::class)
object BuildTypeModule {
    @Provides
    @Singleton
    fun provideCatalogueSource(bundled: BundledCatalogueSource): CatalogueSource = bundled

    @Provides
    @Singleton
    fun provideLinkConnector(serial: BluetoothSerialLinkConnector): LinkConnector = serial
}
