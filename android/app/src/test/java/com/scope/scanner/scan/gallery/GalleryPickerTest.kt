package com.scope.scanner.scan.gallery

import android.net.Uri
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** 选图路由与夹取（计划书 §5.3：Photo Picker / ACTION_OPEN_DOCUMENT）。 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class GalleryPickerTest {

    @Test
    fun `photo picker starts at api 33`() {
        assertEquals(GalleryPicker.Route.OPEN_DOCUMENT, GalleryPicker.routeFor(26))
        assertEquals(GalleryPicker.Route.OPEN_DOCUMENT, GalleryPicker.routeFor(32))
        assertEquals(GalleryPicker.Route.PHOTO_PICKER, GalleryPicker.routeFor(33))
        assertEquals(GalleryPicker.Route.PHOTO_PICKER, GalleryPicker.routeFor(35))
    }

    @Test
    fun `clamp keeps order dedupes and caps at nine`() {
        val uris = (1..12).map { Uri.parse("content://media/picker/$it") } + Uri.parse("content://media/picker/1")
        val clamped = GalleryPicker.clamp(uris)

        assertEquals(GalleryPicker.MAX_ITEMS, clamped.size)
        assertEquals(
            (1..GalleryPicker.MAX_ITEMS).map { "content://media/picker/$it" },
            clamped.map { it.toString() },
        )
    }

    @Test
    fun `labels use the file name when there is one`() {
        val named = Uri.parse("file:///storage/emulated/0/DCIM/IMG_0042.jpg")
        assertEquals("第 1 张 · IMG_0042.jpg", GalleryPicker.labelOf(named, 0))

        val unnamed = Uri.parse("content://media/picker/0")
        assertTrue(GalleryPicker.labelOf(unnamed, 2).startsWith("第 3 张"))
    }

    @Test
    fun `key is the uri string so repeats are dropped`() {
        val uri = Uri.parse("content://media/picker/7")
        assertEquals("content://media/picker/7", GalleryPicker.keyOf(uri))
        assertEquals(1, GalleryPicker.clamp(listOf(uri, uri)).size)
    }

    @Test(expected = IllegalArgumentException::class)
    fun `zero max items is rejected`() {
        GalleryPicker.clamp(listOf(Uri.parse("content://a/1")), maxItems = 0)
    }
}
